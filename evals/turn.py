"""Turn-detection eval: replay audio through the watchdog's decision logic on a
virtual clock, calling the real ASR and turn-detection models.

Why not the live WebSocket: the watchdog measures silence on the wall clock,
so replaying over the socket would take real time per pause. This module
reproduces the watchdog instead:

* audio arrives in 4096-sample chunks (256 ms), like the browser client sends;
* a chunk with RMS above RMS_THRESHOLD counts as speech, as in app/handler.py;
* partial ASR runs every PARTIAL_EVERY_N chunks once 1 s is buffered, and the
  latest partial is the ``curr_line`` the turn model sees;
* every 100 ms tick calls ``app.turn_policy.decide``; a model check advances the
  clock by the measured inference time, because the real watchdog awaits it.

The model's answer does not change when the next check happens, so one pass
per case that records every check's probability is enough to evaluate any
threshold afterwards.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

from app.turn_policy import TurnAction, TurnPolicy, decide

SAMPLE_RATE = 16_000
CHUNK = 4096
CHUNK_S = CHUNK / SAMPLE_RATE
TICK_S = 0.1
FRAME = 320  # 20 ms, for locating speech end and mid-sentence gaps


# ── Case construction ───────────────────────────────────────────────────────

@dataclass(frozen=True)
class TurnCase:
    case_id: str
    kind: str  # "end" (utterance finished) or "mid" (pause inside a sentence)
    audio: np.ndarray  # float32 in [-1, 1]
    speech_end_s: float  # end of the last speech frame before the pause/trailing silence
    resume_s: float | None = None  # where speech restarts ("mid" only)
    pause_s: float | None = None  # inserted pause length ("mid" only)


def frame_rms(audio: np.ndarray) -> np.ndarray:
    n = len(audio) // FRAME
    frames = audio[: n * FRAME].reshape(n, FRAME)
    return np.sqrt(np.mean(frames ** 2, axis=1))


def last_speech_end(audio: np.ndarray, rms_threshold: float) -> float:
    loud = np.flatnonzero(frame_rms(audio) > rms_threshold)
    if loud.size == 0:
        raise ValueError("no frame above the RMS threshold")
    return (loud[-1] + 1) * FRAME / SAMPLE_RATE


def mid_split_point(audio: np.ndarray, lo: float = 0.3, hi: float = 0.7) -> int:
    """Sample index of the quietest 20 ms frame between ``lo`` and ``hi`` of the clip.

    LibriSpeech has no word alignments, so the quietest frame stands in for a
    word boundary. A split can land on a clause boundary, which makes some
    "mid" cases legitimately ambiguous.
    """
    rms = frame_rms(audio)
    a, b = int(len(rms) * lo), max(int(len(rms) * hi), int(len(rms) * lo) + 1)
    return int((a + int(np.argmin(rms[a:b]))) * FRAME + FRAME // 2)


def _noise(n: int, rng: np.random.Generator, level: float) -> np.ndarray:
    return (rng.standard_normal(n) * level).astype(np.float32)


def make_end_case(case_id: str, audio: np.ndarray, rms_threshold: float, trailing_s: float,
                  rng: np.random.Generator, noise_level: float = 1e-3) -> TurnCase:
    audio = np.concatenate([audio, _noise(int(trailing_s * SAMPLE_RATE), rng, noise_level)])
    return TurnCase(case_id, "end", audio, last_speech_end(audio, rms_threshold))


def make_mid_case(case_id: str, audio: np.ndarray, rms_threshold: float, pause_s: float,
                  trailing_s: float, rng: np.random.Generator, noise_level: float = 1e-3) -> TurnCase:
    split = mid_split_point(audio)
    head, tail = audio[:split], audio[split:]
    pause = _noise(int(pause_s * SAMPLE_RATE), rng, noise_level)
    trail = _noise(int(trailing_s * SAMPLE_RATE), rng, noise_level)
    full = np.concatenate([head, pause, tail, trail])
    resume_s = (len(head) + len(pause)) / SAMPLE_RATE
    return TurnCase(case_id, "mid", full, last_speech_end(head, rms_threshold), resume_s, pause_s)


# ── Simulation ──────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Check:
    t: float  # virtual time the check started
    prob: float
    infer_s: float  # measured wall time of the model call


@dataclass
class Trace:
    case_id: str
    kind: str
    speech_end_s: float
    last_speech_arrival_s: float  # arrival of the final chunk above RMS_THRESHOLD
    checks: list[Check] = field(default_factory=list)
    cap_s: float | None = None  # when the SILENCE_MS cap fires (no model commit)
    errors: int = 0  # model calls that raised; the handler treats these as "not done"


AsrFn = Callable[[np.ndarray], str]
TurnFn = Callable[[np.ndarray, str, str], float]


def simulate(case: TurnCase, policy: TurnPolicy, *, rms_threshold: float, asr_fn: AsrFn | None,
             turn_fn: TurnFn | None, prev_line: str = "", window_s: float = 8.0,
             partial_every: int = 4, min_samples: int = SAMPLE_RATE, stop_after_s: float | None = None,
             ) -> Trace:
    """Run one case to the first hard-cap flush (or the end of the audio).

    With ``turn_fn=None`` the model is treated as unavailable (timer only).
    With ``asr_fn=None`` partials are skipped; only the turn model reads them.
    """
    chunks = [case.audio[i:i + CHUNK] for i in range(0, len(case.audio), CHUNK)]
    arrivals = [(i + 1) * CHUNK_S for i in range(len(chunks))]
    speechy = [float(np.sqrt(np.mean(c ** 2))) > rms_threshold for c in chunks]

    last_speech_arrival = max((t for t, s in zip(arrivals, speechy, strict=True) if s), default=0.0)
    trace = Trace(case.case_id, case.kind, case.speech_end_s, last_speech_arrival)
    max_window = int(window_s * SAMPLE_RATE)
    end_t = arrivals[-1] if stop_after_s is None else min(arrivals[-1], stop_after_s)

    buffer: list[np.ndarray] = []
    last_text = ""
    last_speech_at = None
    last_check = float("-inf")
    next_tick = TICK_S
    i = 0

    while True:
        # Deliver every chunk that has arrived before the next tick.
        while i < len(chunks) and arrivals[i] <= next_tick:
            buffer.append(chunks[i])
            if speechy[i]:
                last_speech_at = arrivals[i]
            n_samples = sum(len(c) for c in buffer)
            if (asr_fn and len(buffer) % partial_every == 0 and speechy[i] and n_samples >= min_samples):
                text = asr_fn(np.concatenate(buffer))
                if text:
                    last_text = text
            i += 1

        t = next_tick
        if t > end_t:
            return trace
        next_tick = t + TICK_S
        if last_speech_at is None:
            continue

        action = decide(
            policy,
            has_pending=bool(buffer),
            silence_ms=(t - last_speech_at) * 1000,
            ms_since_last_check=(t - last_check) * 1000,
            model_available=turn_fn is not None,
        )
        if action is TurnAction.FLUSH_TIMEOUT:
            trace.cap_s = t
            return trace
        if action is TurnAction.CHECK_MODEL:
            last_check = t
            window = np.concatenate(buffer)[-max_window:]
            started = time.perf_counter()
            try:
                prob = float(turn_fn(window, prev_line, last_text))
            except Exception:
                # Same as app/handler.py: an inference error means "not done".
                prob = float("nan")
                trace.errors += 1
            infer_s = time.perf_counter() - started
            trace.checks.append(Check(t, prob, infer_s))
            next_tick = t + infer_s + TICK_S


# ── Scoring ─────────────────────────────────────────────────────────────────

def first_commit(trace: Trace, threshold: float | None) -> tuple[float | None, str | None]:
    """Commit time and trigger for a threshold, or the cap alone if ``threshold`` is None."""
    if threshold is not None:
        for c in trace.checks:
            if c.prob >= threshold:
                return c.t + c.infer_s, "model"
    if trace.cap_s is not None:
        return trace.cap_s, "cap"
    return None, None


def is_premature(trace: Trace, commit_s: float | None) -> bool:
    """Committed before the server received the last chunk of speech, so the turn was split."""
    return commit_s is not None and commit_s < trace.last_speech_arrival_s


def score(traces: list[Trace], threshold: float | None) -> dict:
    """Score one strategy over all traces.

    * premature cutoff: the first commit lands before the last speech chunk
      arrives. On "mid" cases this is mostly the inserted pause; on "end" cases
      it can only be a natural pause inside the LibriSpeech utterance.
    * latency: on "end" cases that were not cut early, commit time minus the
      end of the last frame above RMS_THRESHOLD. It includes the up-to-256 ms
      wait for the final chunk to fill, which the browser client also has.
    * missed endpoint: share of those "end" cases the model never called, so
      the SILENCE_MS cap committed them. None for timer-only strategies.
    """
    from evals.scoring import percentiles

    def rate(k, n):
        return k / n if n else None

    ends = [t for t in traces if t.kind == "end"]
    mids = [t for t in traces if t.kind == "mid"]

    latencies, missed, cut_end, no_commit = [], 0, 0, 0
    for tr in ends:
        at, how = first_commit(tr, threshold)
        if at is None:
            no_commit += 1
        elif is_premature(tr, at):
            cut_end += 1
        else:
            latencies.append((at - tr.speech_end_s) * 1000)
            missed += how == "cap"

    cut_mid = sum(is_premature(tr, first_commit(tr, threshold)[0]) for tr in mids)
    return {
        "latency_ms": percentiles(latencies),
        "premature_cutoff_rate": rate(cut_mid + cut_end, len(mids) + len(ends)),
        "premature_cutoff_rate_mid_pause": rate(cut_mid, len(mids)),
        "premature_cutoff_rate_natural_pause": rate(cut_end, len(ends)),
        "missed_endpoint_rate": rate(missed, len(latencies)) if threshold is not None else None,
        "mid_cases": len(mids),
        "end_cases": len(ends),
        "end_cases_without_commit": no_commit,
    }
