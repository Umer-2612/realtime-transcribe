"""Tests for the eval harness. No models or dataset needed."""

import asyncio

import numpy as np
import pytest
import websockets

from app.handler import handle
from app.turn_policy import TurnPolicy
from evals import librispeech, turn
from evals.asr import run_all, summarize
from evals.scoring import corpus_wer, normalize, percentiles

SR = 16_000
POLICY = TurnPolicy(silence_ms=1500, debounce_ms=300, prob_threshold=0.5)
RMS = 0.01


def _speech(seconds, rng=None):
    rng = rng or np.random.default_rng(0)
    return (rng.standard_normal(int(seconds * SR)) * 0.2).astype(np.float32)


# ── scoring ─────────────────────────────────────────────────────────────────

def test_normalizer_matches_whisper_style():
    assert normalize("Mr. Smith, it's 20 o'clock!") == normalize("mister smith it is 20 o'clock")


def test_corpus_wer_counts_errors_after_normalizing():
    out = corpus_wer(["HELLO THERE WORLD", "GOOD MORNING"], ["Hello, there world.", "good evening"])
    assert out["reference_words"] == 5
    assert out["substitutions"] == 1
    assert out["wer"] == pytest.approx(1 / 5)


def test_corpus_wer_scores_empty_hypothesis_as_deletions():
    out = corpus_wer(["GREEN APPLES"], [""])
    assert out["deletions"] == 2 and out["wer"] == 1.0


def test_percentiles_handles_empty():
    assert percentiles([])["median"] is None
    assert percentiles([1, 2, 3])["median"] == 2


# ── dataset ─────────────────────────────────────────────────────────────────

def test_find_and_select_is_deterministic(tmp_path):
    chapter = tmp_path / "1" / "2"
    chapter.mkdir(parents=True)
    (chapter / "1-2.trans.txt").write_text("".join(f"1-2-{i:04d} WORD {i}\n" for i in range(50)))

    utts = librispeech.find_utterances(tmp_path)
    a = librispeech.select(utts, 10, seed=7)
    b = librispeech.select(list(reversed(utts)), 10, seed=7)

    assert len(utts) == 50
    assert [u.utt_id for u in a] == [u.utt_id for u in b]
    assert librispeech.subset_fingerprint(a) == librispeech.subset_fingerprint(b)
    assert a[0].text.startswith("WORD")


def test_find_raises_without_data(tmp_path):
    with pytest.raises(FileNotFoundError):
        librispeech.find_utterances(tmp_path)


# ── case construction ───────────────────────────────────────────────────────

def test_end_case_marks_speech_end_before_trailing_silence():
    case = turn.make_end_case("u/end", _speech(2.0), RMS, trailing_s=2.5, rng=np.random.default_rng(0))
    assert case.speech_end_s == pytest.approx(2.0, abs=0.02)
    assert len(case.audio) == int(4.5 * SR)


def test_mid_case_inserts_pause_at_the_quietest_frame():
    audio = _speech(3.0)
    audio[int(1.5 * SR):int(1.6 * SR)] = 0  # a word gap in the middle
    case = turn.make_mid_case("u/mid", audio, RMS, pause_s=0.8, trailing_s=2.5, rng=np.random.default_rng(0))
    assert 1.5 <= case.speech_end_s <= 1.62
    assert case.resume_s == pytest.approx(case.speech_end_s + 0.8, abs=0.12)
    assert case.kind == "mid"


# ── simulation ──────────────────────────────────────────────────────────────

def _end_case(speech_s=2.0):
    return turn.make_end_case("u/end", _speech(speech_s), RMS, trailing_s=2.5, rng=np.random.default_rng(1))


def test_timer_only_commits_at_the_cap():
    trace = turn.simulate(_end_case(), POLICY, rms_threshold=RMS, asr_fn=None, turn_fn=None)
    assert trace.checks == []
    silence_at_cap = trace.cap_s - turn.CHUNK_S * np.ceil(2.0 / turn.CHUNK_S)
    assert 1.5 <= silence_at_cap < 1.5 + turn.TICK_S + 1e-9


def test_model_checks_are_debounced_and_feed_curr_line():
    seen = []

    def turn_fn(audio, prev, curr):
        seen.append(curr)
        return 0.0

    trace = turn.simulate(_end_case(), POLICY, rms_threshold=RMS, asr_fn=lambda a: "partial text",
                          turn_fn=turn_fn)
    times = [c.t for c in trace.checks]
    assert len(times) >= 3
    assert all(b - a >= 0.3 - 1e-9 for a, b in zip(times, times[1:], strict=False))
    assert set(seen) == {"partial text"}
    assert trace.cap_s is not None  # model never said done, so the cap fired


def test_first_commit_uses_threshold_then_cap():
    trace = turn.Trace("x", "end", 1.0, 1.0,
                       checks=[turn.Check(1.4, 0.3, 0.05), turn.Check(1.8, 0.7, 0.05)], cap_s=2.6)
    assert turn.first_commit(trace, 0.5) == (pytest.approx(1.85), "model")
    assert turn.first_commit(trace, 0.9) == (2.6, "cap")
    assert turn.first_commit(trace, None) == (2.6, "cap")


def test_nan_probability_from_a_failed_call_never_commits():
    trace = turn.Trace("x", "end", 1.0, 1.0, checks=[turn.Check(1.4, float("nan"), 0.0)], cap_s=2.6)
    assert turn.first_commit(trace, 0.1) == (2.6, "cap")


def test_simulate_treats_model_errors_as_not_done():
    def broken(*args):
        raise IndexError("argmax(): Expected reduction dim 1 to have non-zero size.")

    trace = turn.simulate(_end_case(), POLICY, rms_threshold=RMS, asr_fn=None, turn_fn=broken)
    assert trace.errors == len(trace.checks) > 0
    assert trace.cap_s is not None


def test_score_counts_cutoffs_latency_and_misses():
    end_fast = turn.Trace("a", "end", 1.0, 1.0, checks=[turn.Check(1.4, 0.9, 0.0)], cap_s=2.6)
    end_miss = turn.Trace("b", "end", 1.0, 1.0, checks=[turn.Check(1.4, 0.1, 0.0)], cap_s=2.6)
    end_natural_cut = turn.Trace("c", "end", 3.0, 3.0, checks=[turn.Check(1.4, 0.9, 0.0)])
    mid_cut = turn.Trace("d", "mid", 1.0, 2.0, checks=[turn.Check(1.4, 0.8, 0.0)])
    mid_ok = turn.Trace("e", "mid", 1.0, 2.0, checks=[turn.Check(1.4, 0.2, 0.0)], cap_s=5.0)

    s = turn.score([end_fast, end_miss, end_natural_cut, mid_cut, mid_ok], threshold=0.5)

    assert s["latency_ms"]["n"] == 2  # the naturally cut end case has no latency
    assert s["latency_ms"]["median"] == pytest.approx(1000)  # (400 + 1600) / 2
    assert s["missed_endpoint_rate"] == 0.5
    assert s["premature_cutoff_rate_mid_pause"] == 0.5
    assert s["premature_cutoff_rate_natural_pause"] == pytest.approx(1 / 3)
    assert s["premature_cutoff_rate"] == pytest.approx(2 / 5)
    assert turn.score([end_fast], threshold=None)["missed_endpoint_rate"] is None


def test_mid_case_end_to_end_with_eager_model_is_a_cutoff():
    audio = _speech(3.0)
    audio[int(1.5 * SR):int(1.6 * SR)] = 0
    case = turn.make_mid_case("u/mid", audio, RMS, pause_s=1.2, trailing_s=2.5, rng=np.random.default_rng(0))

    eager = turn.simulate(case, POLICY, rms_threshold=RMS, asr_fn=None, turn_fn=lambda *a: 0.99)
    timer = turn.simulate(case, POLICY, rms_threshold=RMS, asr_fn=None, turn_fn=None)

    assert turn.score([eager], 0.5)["premature_cutoff_rate_mid_pause"] == 1.0
    assert turn.score([timer], None)["premature_cutoff_rate_mid_pause"] == 0.0


# ── WebSocket replay (stubbed ASR from conftest) ────────────────────────────

def test_asr_replay_goes_through_the_websocket_handler(fake_asr):
    fake_asr.text = "<|en|>he hoped there would be stew"
    audio = (_speech(2.0) * 32767).astype(np.int16)

    async def run():
        async with websockets.serve(handle, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            return await run_all(f"ws://127.0.0.1:{port}", [("u1", audio), ("u2", audio)])

    results = asyncio.run(run())
    assert [r.hypothesis for r in results] == ["he hoped there would be stew"] * 2
    assert all(r.got_final and r.audio_s == pytest.approx(2.0) for r in results)
    assert summarize(results)["rtf"] > 0
    assert summarize(results)["no_final"] == 0
