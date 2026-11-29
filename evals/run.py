"""Entry point for `make eval`.

    python -m evals.run --data evals/data/LibriSpeech/test-clean --n 200 --turn-n 100

Loads the production models (app.model, app.turn_detector), so MODEL_ID,
TURN_MODEL_ID and HF_TOKEN apply exactly as they do for the server.
"""

import argparse
import asyncio
import json
import logging
import os
import platform
import subprocess
import sys
import time
from dataclasses import asdict
from pathlib import Path

import numpy as np

from evals import librispeech, turn
from evals.scoring import corpus_wer, percentiles

log = logging.getLogger("evals")

THRESHOLDS = [round(x, 2) for x in np.arange(0.1, 0.95, 0.1)]
TIMER_SWEEP_MS = [300, 500, 750, 1000, 1250, 1500]
MID_PAUSES_S = [0.5, 0.8, 1.2]
TRAILING_S = 2.5


def _git(*args: str) -> str | None:
    try:
        return subprocess.check_output(["git", *args], text=True, stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def environment() -> dict:
    import torch

    cpu = platform.processor()
    if sys.platform == "darwin":
        cpu = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True,
                             text=True).stdout.strip() or cpu
    return {
        "platform": platform.platform(),
        "cpu": cpu,
        "cpu_count": os.cpu_count(),
        "python": platform.python_version(),
        "torch": torch.__version__,
        "torch_threads": torch.get_num_threads(),
        "cuda": torch.cuda.is_available(),
        "commit": _git("rev-parse", "HEAD"),
        "dirty": bool(_git("status", "--porcelain", "--untracked-files=no")),
    }


def model_revisions() -> dict:
    from app import config, turn_detector

    out = {"asr": {"model_id": config.MODEL_ID, "revision": None},
           "turn": {"model_id": config.TURN_MODEL_ID, "revision": config.TURN_MODEL_REVISION,
                    "loaded": turn_detector.available()}}
    # A local snapshot path (e.g. a Hugging Face cache dir) ends in the commit hash.
    path = Path(config.MODEL_ID)
    if path.is_dir() and path.parent.name == "snapshots":
        out["asr"]["revision"] = path.name
        out["asr"]["source"] = path.parent.parent.name
    try:
        from huggingface_hub import scan_cache_dir

        for repo in scan_cache_dir().repos:
            if repo.repo_id == config.TURN_MODEL_ID:
                out["turn"]["cached_revisions"] = sorted(r.commit_hash for r in repo.revisions)
    except Exception as e:  # cache scan is best effort; it only adds provenance
        out["turn"]["cache_scan_error"] = repr(e)
    return out


# ── ASR ─────────────────────────────────────────────────────────────────────

async def _asr(utts: list[librispeech.Utterance]) -> dict:
    """WER and RTF over the WebSocket path, committing only on "end".

    Replaying faster than real time breaks the wall-clock silence watchdog:
    while partial inference holds up the message loop, the watchdog sees a
    gap and may end the turn mid-utterance. The turn logic is measured
    separately in _turn(), so here it is pushed out of reach.
    """
    import websockets

    import main
    from app import config
    from evals.asr import run_all, summarize

    saved = config.SILENCE_MS, config.TURN_DEBOUNCE_MS
    config.SILENCE_MS = config.TURN_DEBOUNCE_MS = 10**12
    try:
        return await _asr_replay(utts, websockets, main, run_all, summarize)
    finally:
        config.SILENCE_MS, config.TURN_DEBOUNCE_MS = saved


async def _asr_replay(utts, websockets, main, run_all, summarize) -> dict:
    async with websockets.serve(main.handle, "127.0.0.1", 0, process_request=main.process_request,
                                max_size=None) as server:
        port = server.sockets[0].getsockname()[1]
        items = ((u.utt_id, librispeech.load_int16(u.path)) for u in utts)
        done = []

        def progress(r):
            done.append(r)
            if len(done) % 20 == 0:
                log.info("asr progress", extra={"done": len(done), "total": len(utts)})

        results = await run_all(f"ws://127.0.0.1:{port}", items, on_result=progress)

    refs = {u.utt_id: u.text for u in utts}
    wer = corpus_wer([refs[r.utt_id] for r in results], [r.hypothesis for r in results])
    return {
        **wer,
        **summarize(results),
        "final_latency_s": percentiles([r.final_s for r in results if r.got_final]),
        "per_utterance": [asdict(r) | {"reference": refs[r.utt_id]} for r in results],
    }


# ── Turn detection ──────────────────────────────────────────────────────────

def _build_cases(utts, rms_threshold: float, seed: int) -> list[turn.TurnCase]:
    rng = np.random.default_rng(seed)
    cases = []
    for k, u in enumerate(utts):
        audio = librispeech.load_int16(u.path).astype(np.float32) / 32768.0
        cases.append(turn.make_end_case(f"{u.utt_id}/end", audio, rms_threshold, TRAILING_S, rng))
        pause = MID_PAUSES_S[k % len(MID_PAUSES_S)]
        cases.append(turn.make_mid_case(f"{u.utt_id}/mid{pause}", audio, rms_threshold, pause, TRAILING_S, rng))
    return cases


def _turn(utts: list[librispeech.Utterance], seed: int) -> dict:
    from app import config, model, turn_detector
    from app.text import clean
    from app.turn_policy import TurnPolicy

    if not turn_detector.available():
        raise RuntimeError("turn-detection model did not load; see the log above (gated repo? HF_TOKEN?)")

    def asr_fn(audio):
        result = model.infer_offline(audio, config.LANGUAGE)
        return clean(result[0].get("text", "")) if result else ""

    def turn_fn(audio, prev_line, curr_line):
        return turn_detector.predict(audio, prev_line, curr_line)["prob_endpoint"]

    policy = TurnPolicy.from_config()
    cases = _build_cases(utts, config.RMS_THRESHOLD, seed)
    traces = []
    for k, case in enumerate(cases, 1):
        traces.append(turn.simulate(case, policy, rms_threshold=config.RMS_THRESHOLD, asr_fn=asr_fn,
                                    turn_fn=turn_fn, window_s=config.TURN_AUDIO_WINDOW_S,
                                    partial_every=config.PARTIAL_EVERY_N, min_samples=config.MIN_SAMPLES))
        if k % 20 == 0:
            log.info("turn progress", extra={"done": k, "total": len(cases)})
    errors = sum(t.errors for t in traces)

    timer = {}
    for ms in TIMER_SWEEP_MS:
        p = TurnPolicy(silence_ms=ms, debounce_ms=policy.debounce_ms, prob_threshold=policy.prob_threshold)
        t_traces = [turn.simulate(c, p, rms_threshold=config.RMS_THRESHOLD, asr_fn=None, turn_fn=None)
                    for c in cases]
        timer[str(ms)] = turn.score(t_traces, threshold=None)

    model_sweep = {str(th): turn.score(traces, threshold=th) for th in THRESHOLDS}
    infer = [c.infer_s * 1000 for tr in traces for c in tr.checks]
    return {
        "policy": asdict(policy),
        "cases": {"end": sum(c.kind == "end" for c in cases), "mid": sum(c.kind == "mid" for c in cases),
                  "mid_pauses_s": MID_PAUSES_S, "trailing_silence_s": TRAILING_S},
        "timer_only": timer,
        "model_with_cap": model_sweep,
        "turn_model_inference_ms": percentiles(infer),
        "turn_model_errors": errors,
        "headline": {
            "timer_1500ms": timer.get("1500"),
            f"vogent_threshold_{policy.prob_threshold}": turn.score(traces, threshold=policy.prob_threshold),
        },
        "traces": [asdict(t) for t in traces],
    }


def plot(results: dict, out: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    t = results["turn"]
    fig, ax = plt.subplots(figsize=(7, 4.5))
    for label, series, key_fmt in (("timer only (SILENCE_MS)", t["timer_only"], "{} ms"),
                                   ("vogent-turn + 1.5 s cap (threshold)", t["model_with_cap"], "{}")):
        xs = [v["premature_cutoff_rate"] * 100 for v in series.values()]
        ys = [v["latency_ms"]["median"] for v in series.values()]
        ax.plot(xs, ys, marker="o", label=label)
        for k, x, y in zip(series, xs, ys, strict=True):
            ax.annotate(key_fmt.format(k), (x, y), textcoords="offset points", xytext=(4, 4), fontsize=7)
    ax.set_xlabel("premature cutoffs on mid-sentence pauses (%)")
    ax.set_ylabel("median commit latency after end of speech (ms)")
    ax.set_title("End-of-turn latency vs premature cutoffs")
    ax.grid(alpha=0.3)
    ax.legend()
    fig.tight_layout()
    fig.savefig(out, dpi=150)


def main_cli(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", type=Path, default=Path("evals/data/LibriSpeech/test-clean"))
    parser.add_argument("--n", type=int, default=200, help="utterances for the ASR eval")
    parser.add_argument("--turn-n", type=int, default=100,
                        help="utterances for the turn eval (each gives one end and one mid case)")
    parser.add_argument("--seed", type=int, default=1234)
    parser.add_argument("--out", type=Path, default=Path("evals/results"))
    parser.add_argument("--skip-asr", action="store_true")
    parser.add_argument("--skip-turn", action="store_true")
    args = parser.parse_args(argv)

    from app import log as app_log

    app_log.setup(fmt=os.getenv("LOG_FORMAT", "text"))
    logging.getLogger("matplotlib").setLevel(logging.WARNING)

    all_utts = librispeech.find_utterances(args.data)
    utts = librispeech.select(all_utts, args.n, args.seed)
    turn_utts = utts[: args.turn_n]

    started = time.time()
    results = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
        "environment": environment(),
        "dataset": {"name": "LibriSpeech test-clean", "url": librispeech.URL, "seed": args.seed,
                    "available": len(all_utts), "asr_n": len(utts), "turn_n": len(turn_utts),
                    "subset_sha256_16": librispeech.subset_fingerprint(utts)},
        "config": {k: os.getenv(k) for k in ("MODEL_ID", "LANGUAGE", "SILENCE_MS", "RMS_THRESHOLD",
                                              "TURN_PROB_THRESHOLD", "TURN_DEBOUNCE_MS", "TURN_MODEL_ID")},
    }
    if not args.skip_asr:
        results["asr"] = asyncio.run(_asr(utts))
        log.info("asr done", extra={"wer": results["asr"]["wer"], "rtf": results["asr"]["rtf"]})
    if not args.skip_turn:
        results["turn"] = _turn(turn_utts, args.seed)
    results["models"] = model_revisions()
    results["elapsed_s"] = round(time.time() - started, 1)

    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "results.json").write_text(json.dumps(results, indent=2) + "\n")
    if "turn" in results:
        plot(results, args.out / "turn_sweep.png")
    log.info("wrote results", extra={"path": str(args.out / "results.json")})
    return 0


if __name__ == "__main__":
    sys.exit(main_cli())
