"""LibriSpeech test-clean loading and fixed-seed subset selection."""

import hashlib
import random
from dataclasses import dataclass
from pathlib import Path

import numpy as np

URL = "https://www.openslr.org/resources/12/test-clean.tar.gz"
MD5 = "32fa31d27d2e1cad72775fee3f4849a9"  # from https://www.openslr.org/resources/12/md5sum.txt
SAMPLE_RATE = 16_000


@dataclass(frozen=True)
class Utterance:
    utt_id: str
    path: Path
    text: str


def find_utterances(root: Path) -> list[Utterance]:
    """Read every *.trans.txt under ``root`` (the test-clean directory)."""
    utts = []
    for trans in sorted(root.rglob("*.trans.txt")):
        for line in trans.read_text().splitlines():
            utt_id, _, text = line.partition(" ")
            if utt_id:
                utts.append(Utterance(utt_id, trans.parent / f"{utt_id}.flac", text))
    if not utts:
        raise FileNotFoundError(f"no LibriSpeech transcripts under {root}; run `make eval-data`")
    return utts


def select(utts: list[Utterance], n: int, seed: int) -> list[Utterance]:
    ordered = sorted(utts, key=lambda u: u.utt_id)
    if n >= len(ordered):
        return ordered
    return sorted(random.Random(seed).sample(ordered, n), key=lambda u: u.utt_id)


def subset_fingerprint(utts: list[Utterance]) -> str:
    return hashlib.sha256("\n".join(u.utt_id for u in utts).encode()).hexdigest()[:16]


def load_int16(path: Path) -> np.ndarray:
    import soundfile as sf

    audio, sr = sf.read(path, dtype="int16")
    if sr != SAMPLE_RATE:
        raise ValueError(f"{path}: expected {SAMPLE_RATE} Hz, got {sr}")
    return audio
