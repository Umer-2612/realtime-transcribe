import asyncio
import json
import logging
import time

import numpy as np
import websockets

from app import config, metrics, turn_detector
from app.model import executor, infer_offline, infer_streaming
from app.text import clean
from app.turn_policy import TurnAction, TurnPolicy, decide, is_turn_complete

log = logging.getLogger(__name__)

_conn_counter = 0


async def handle(websocket):
    global _conn_counter
    _conn_counter += 1
    conn_id = _conn_counter
    ctx = {"conn_id": conn_id}
    log.info("connected", extra={**ctx, "remote": str(websocket.remote_address)})
    metrics.ACTIVE_CONNECTIONS.inc()

    loop             = asyncio.get_event_loop()
    policy           = TurnPolicy.from_config()
    chunk_count      = 0
    last_text        = ""
    last_speech_at   = 0.0
    last_turn_check  = 0.0
    session_lang     = config.LANGUAGE
    prev_line        = ""

    cache: dict                     = {}
    audio_buffer: list[np.ndarray]  = []
    turn_window: list[np.ndarray]   = []
    turn_window_samples             = 0
    _infer_lock                     = asyncio.Lock()
    _turn_lock                      = asyncio.Lock()

    await _send(websocket, {"type": "ready"})

    # ── Inference ─────────────────────────────────────────────────────────────

    async def _run_streaming(audio: np.ndarray, is_final: bool) -> str:
        async with _infer_lock:
            result = await loop.run_in_executor(
                executor, infer_streaming, audio, cache, is_final
            )
            return clean(result[0].get("text", "")) if result else ""

    async def _run_offline() -> str:
        if not audio_buffer:
            return ""
        combined = np.concatenate(audio_buffer)
        if len(combined) < config.MIN_SAMPLES:
            return ""
        async with _infer_lock:
            result = await loop.run_in_executor(
                executor, infer_offline, combined, session_lang
            )
            return clean(result[0].get("text", "")) if result else ""

    # ── Emitters ──────────────────────────────────────────────────────────────

    async def emit_partial(text: str):
        nonlocal last_text
        if not text or text == last_text:
            return
        last_text = text
        log.debug("partial", extra={**ctx, "text": text})
        await _send(websocket, {"type": "partial", "text": text})

    async def flush_final(reason: str):
        nonlocal last_text, last_speech_at, last_turn_check, turn_window_samples

        if config.IS_STREAMING:
            tail  = await _run_streaming(np.zeros(160, dtype=np.float32), is_final=True)
            final = (last_text + tail) if tail else last_text
        else:
            final = await _run_offline() or last_text

        last_text = ""
        last_speech_at = 0.0
        last_turn_check = 0.0
        cache.clear()
        audio_buffer.clear()
        turn_window.clear()
        turn_window_samples = 0

        if final:
            log.info("final", extra={**ctx, "reason": reason, "text": final})
            metrics.TURNS_COMMITTED.labels(reason=reason).inc()
            await _send(websocket, {"type": "final", "text": final})

    # ── Silence / turn watchdog ──────────────────────────────────────────────

    async def _check_turn_complete(silence_ms: float) -> bool:
        """Ask vogent-turn if the pause looks like a finished turn."""
        window_audio = np.concatenate(turn_window) if turn_window else np.zeros(1, dtype=np.float32)
        started = time.perf_counter()
        try:
            async with _turn_lock:
                result = await loop.run_in_executor(
                    executor, turn_detector.predict, window_audio, prev_line, last_text
                )
        except Exception:
            log.exception("turn detector inference failed", extra=ctx)
            metrics.TURN_FALLBACK.labels(reason="inference_error").inc()
            return False
        finally:
            metrics.TURN_CHECK_LATENCY.observe(time.perf_counter() - started)

        log.debug(
            "turn check",
            extra={**ctx, "prob_endpoint": round(result["prob_endpoint"], 3),
                   "silence_ms": round(silence_ms), "curr": last_text},
        )
        return is_turn_complete(policy, result["prob_endpoint"])

    async def watchdog():
        nonlocal last_turn_check
        while True:
            await asyncio.sleep(0.1)
            if not last_speech_at:
                continue

            now = time.monotonic()
            action = decide(
                policy,
                has_pending=bool(last_text or audio_buffer),
                silence_ms=(now - last_speech_at) * 1000,
                ms_since_last_check=(now - last_turn_check) * 1000,
                model_available=turn_detector.available(),
            )

            reason = None
            if action is TurnAction.FLUSH_TIMEOUT:
                reason = "silence_timeout"
                fallback = "hard_cap" if turn_detector.available() else "model_unavailable"
                metrics.TURN_FALLBACK.labels(reason=fallback).inc()
            elif action is TurnAction.CHECK_MODEL:
                last_turn_check = now
                if await _check_turn_complete((now - last_speech_at) * 1000):
                    reason = "turn_complete"

            if reason:
                try:
                    await flush_final(reason)
                except Exception:
                    log.exception("flush failed", extra={**ctx, "reason": reason})

    async def timeout_guard():
        await asyncio.sleep(config.SESSION_TIMEOUT)
        try:
            await _send(websocket, {"type": "timeout"})
            await websocket.close()
        except Exception:
            log.debug("could not send timeout, socket already closed", extra=ctx)

    wd_task  = asyncio.create_task(watchdog())
    to_task  = asyncio.create_task(timeout_guard())

    # ── Message loop ──────────────────────────────────────────────────────────

    try:
        async for raw in websocket:
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                await _send(websocket, {"type": "error", "message": "invalid JSON"})
                continue

            t = msg.get("type")

            if t == "start":
                lang = msg.get("language", "").strip()
                if lang:
                    session_lang = lang
                prev_line = msg.get("prev_line", prev_line)
                log.info("start", extra={**ctx, "language": session_lang, "prev_line": prev_line})

            elif t == "context":
                # Interview platform calls this whenever the interviewer asks
                # a new question, so turn detection has the right prompt for
                # judging whether the candidate's answer is finished.
                prev_line = msg.get("prev_line", "")
                log.info("context", extra={**ctx, "prev_line": prev_line})

            elif t == "audio":
                hex_data = msg.get("data", "")
                if not hex_data:
                    continue
                chunk_count += 1
                try:
                    pcm = bytes.fromhex(hex_data)
                except ValueError:
                    await _send(websocket, {"type": "error", "message": "data must be hex-encoded int16 PCM"})
                    continue

                audio     = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
                rms       = float(np.sqrt(np.mean(audio ** 2)))
                is_speech = rms > config.RMS_THRESHOLD

                if is_speech:
                    last_speech_at = time.monotonic()

                if turn_detector.available():
                    turn_window.append(audio)
                    turn_window_samples += len(audio)
                    max_window_samples = int(config.TURN_AUDIO_WINDOW_S * config.SAMPLE_RATE)
                    while turn_window_samples > max_window_samples and len(turn_window) > 1:
                        turn_window_samples -= len(turn_window.pop(0))

                if config.IS_STREAMING:
                    await emit_partial(await _run_streaming(audio, is_final=False))
                else:
                    audio_buffer.append(audio)
                    buf_samples = sum(len(a) for a in audio_buffer)
                    if (len(audio_buffer) % config.PARTIAL_EVERY_N == 0
                            and is_speech
                            and buf_samples >= config.MIN_SAMPLES):
                        await emit_partial(await _run_offline())

            elif t == "end":
                log.info("end", extra=ctx)
                await flush_final("client_end")

            else:
                await _send(websocket, {"type": "error", "message": f"unknown type: {t!r}"})

    except websockets.exceptions.ConnectionClosed as e:
        log.info("closed", extra={**ctx, "code": e.code})
    except Exception:
        log.exception("connection error", extra=ctx)
    finally:
        wd_task.cancel()
        to_task.cancel()
        metrics.ACTIVE_CONNECTIONS.dec()
        log.info("disconnected", extra={**ctx, "chunks": chunk_count})


async def _send(ws, payload: dict):
    await ws.send(json.dumps(payload))
