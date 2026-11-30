"""Drive app.handler over a real WebSocket with the models stubbed out."""

import asyncio
import json
import time

import numpy as np
import pytest
import websockets

from app import config, turn_detector
from app.handler import handle

CHUNK = 4096  # what examples/browser/worklet.js sends: 256 ms at 16 kHz


def _chunk_hex(amplitude: float) -> str:
    rng = np.random.default_rng(0)
    samples = (rng.standard_normal(CHUNK) * amplitude * 32767).clip(-32768, 32767)
    return samples.astype(np.int16).tobytes().hex()


SPEECH = _chunk_hex(0.2)


async def _speak_then_wait_for_final(n_chunks: int = 8, timeout: float = 5.0):
    """Send ~2 s of loud audio, stop, and time how long the final takes."""
    async with websockets.serve(handle, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        async with websockets.connect(f"ws://127.0.0.1:{port}") as ws:
            assert json.loads(await ws.recv()) == {"type": "ready"}
            await ws.send(json.dumps({"type": "start", "language": "en"}))
            for _ in range(n_chunks):
                await ws.send(json.dumps({"type": "audio", "data": SPEECH}))
            stopped_at = time.monotonic()

            deadline = stopped_at + timeout
            while time.monotonic() < deadline:
                msg = json.loads(await asyncio.wait_for(ws.recv(), deadline - time.monotonic()))
                if msg["type"] == "final":
                    return msg["text"], (time.monotonic() - stopped_at) * 1000
    raise AssertionError("no final received")


@pytest.fixture
def fast_timings(monkeypatch):
    monkeypatch.setattr(config, "SILENCE_MS", 1200)
    monkeypatch.setattr(config, "TURN_DEBOUNCE_MS", 200)
    monkeypatch.setattr(config, "TURN_PROB_THRESHOLD", 0.5)


def test_model_says_done_commits_before_timer(monkeypatch, fast_timings, fake_turn_model):
    fake_turn_model.prob = 0.9
    monkeypatch.setattr(turn_detector, "_detector", fake_turn_model())

    text, latency_ms = asyncio.run(_speak_then_wait_for_final())

    assert text == "hello world"
    assert latency_ms < 900


def test_model_says_continue_falls_through_to_timer(monkeypatch, fast_timings, fake_turn_model):
    fake_turn_model.prob = 0.1
    monkeypatch.setattr(turn_detector, "_detector", fake_turn_model())

    _, latency_ms = asyncio.run(_speak_then_wait_for_final())

    assert latency_ms >= 1100


def test_missing_model_uses_timer_only(monkeypatch, fast_timings):
    monkeypatch.setattr(turn_detector, "_detector", None)

    text, latency_ms = asyncio.run(_speak_then_wait_for_final())

    assert text == "hello world"
    assert latency_ms >= 1100


def test_turn_model_error_does_not_drop_the_turn(monkeypatch, fast_timings):
    class Broken:
        def predict(self, *args, **kwargs):
            raise RuntimeError("boom")

    monkeypatch.setattr(turn_detector, "_detector", Broken())

    text, latency_ms = asyncio.run(_speak_then_wait_for_final())

    assert text == "hello world"
    assert latency_ms >= 1100


def test_rejects_bad_messages():
    async def run():
        async with websockets.serve(handle, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            async with websockets.connect(f"ws://127.0.0.1:{port}") as ws:
                await ws.recv()
                await ws.send("not json")
                first = json.loads(await ws.recv())
                await ws.send(json.dumps({"type": "audio", "data": "zz"}))
                second = json.loads(await ws.recv())
                await ws.send(json.dumps({"type": "nope"}))
                third = json.loads(await ws.recv())
                return first, second, third

    first, second, third = asyncio.run(run())
    assert first == {"type": "error", "message": "invalid JSON"}
    assert second["type"] == "error" and "hex" in second["message"]
    assert third["type"] == "error" and "unknown type" in third["message"]
