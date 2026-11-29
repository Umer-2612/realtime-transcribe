"""Replay utterances through the real WebSocket handler, faster than real time.

Each utterance is sent as 4096-sample int16 chunks (what the browser client
sends) with no pacing, followed by {"type": "end"}. The server runs the same
code path as production: partial inference every few chunks, then a final
pass on "end".
"""

import asyncio
import json
import time
from dataclasses import dataclass

import numpy as np
import websockets

CHUNK = 4096


@dataclass(frozen=True)
class AsrResult:
    utt_id: str
    hypothesis: str
    audio_s: float
    wall_s: float  # first chunk sent -> final received
    final_s: float  # "end" sent -> final received
    got_final: bool


async def transcribe(url: str, utt_id: str, audio: np.ndarray, language: str = "en",
                     timeout_s: float = 30.0) -> AsrResult:
    """Send one utterance and wait for its final.

    The server sends no final when the transcript is empty, so a timeout after
    "end" is recorded as an empty hypothesis (scored as all deletions).
    """
    async with websockets.connect(url, max_size=None) as ws:
        ready = json.loads(await ws.recv())
        if ready.get("type") != "ready":
            raise RuntimeError(f"unexpected greeting: {ready}")
        await ws.send(json.dumps({"type": "start", "language": language}))

        started = time.perf_counter()
        for i in range(0, len(audio), CHUNK):
            await ws.send(json.dumps({"type": "audio", "data": audio[i:i + CHUNK].tobytes().hex()}))
        ended = time.perf_counter()
        await ws.send(json.dumps({"type": "end"}))

        hypothesis = ""
        got_final = False
        deadline = ended + timeout_s
        while True:
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                break
            try:
                msg = json.loads(await asyncio.wait_for(ws.recv(), remaining))
            except TimeoutError:
                break
            if msg.get("type") == "final":
                hypothesis = msg["text"]
                got_final = True
                break
            if msg.get("type") == "error":
                raise RuntimeError(f"{utt_id}: server error {msg}")
        done = time.perf_counter()

    return AsrResult(utt_id, hypothesis, len(audio) / 16_000, done - started, done - ended, got_final)


async def run_all(url: str, items, language: str = "en", on_result=None) -> list[AsrResult]:
    """``items`` yields (utt_id, int16 audio). Runs one utterance at a time."""
    results = []
    for utt_id, audio in items:
        result = await transcribe(url, utt_id, audio, language)
        results.append(result)
        if on_result:
            on_result(result)
    return results


def summarize(results: list[AsrResult]) -> dict:
    """RTF = total wall time / total audio time, over utterances that got a final.

    Utterances with no final would otherwise add the client timeout to the
    wall time, so they are counted separately.
    """
    timed = [r for r in results if r.got_final]
    audio = sum(r.audio_s for r in timed)
    wall = sum(r.wall_s for r in timed)
    return {
        "audio_seconds": audio,
        "wall_seconds": wall,
        "rtf": wall / audio if audio else None,
        "no_final": len(results) - len(timed),
    }
