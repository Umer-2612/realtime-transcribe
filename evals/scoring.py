"""WER and summary statistics."""

import jiwer
import numpy as np
from whisper_normalizer.english import EnglishTextNormalizer

_normalize = EnglishTextNormalizer()


def normalize(text: str) -> str:
    return _normalize(text)


def corpus_wer(refs: list[str], hyps: list[str]) -> dict:
    """Corpus-level WER after Whisper's English normalizer.

    Empty normalized references are dropped (jiwer rejects them); empty
    hypotheses are kept and count as deletions.
    """
    pairs = [(normalize(r), normalize(h)) for r, h in zip(refs, hyps, strict=True)]
    pairs = [(r, h) for r, h in pairs if r]
    out = jiwer.process_words([r for r, _ in pairs], [h for _, h in pairs])
    n_ref = out.hits + out.substitutions + out.deletions
    return {
        "wer": out.wer,
        "substitutions": out.substitutions,
        "deletions": out.deletions,
        "insertions": out.insertions,
        "reference_words": n_ref,
        "utterances": len(pairs),
    }


def percentiles(values: list[float]) -> dict:
    if not values:
        return {"n": 0, "median": None, "p95": None, "mean": None}
    arr = np.asarray(values, dtype=float)
    return {
        "n": int(arr.size),
        "median": float(np.median(arr)),
        "p95": float(np.percentile(arr, 95)),
        "mean": float(arr.mean()),
    }
