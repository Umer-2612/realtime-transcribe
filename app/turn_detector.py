"""Model-based turn-completion detection (vogent-turn).

Loaded eagerly at import time, same as app/model.py. Wrapped in try/except
because the weights live in a gated Hugging Face repo — a missing HF_TOKEN,
unapproved access, or a network blip must not take down transcription, so a
failure here just disables turn detection and app/handler.py falls back to
the plain SILENCE_MS timer.
"""

import logging

import numpy as np

from app import config

log = logging.getLogger(__name__)

_detector = None

if config.TURN_DETECTION_ENABLED:
    try:
        from vogent_turn import TurnDetector

        log.info("loading turn-detection model", extra={"model_id": config.TURN_MODEL_ID})
        _detector = TurnDetector(
            model_name=config.TURN_MODEL_ID,
            revision=config.TURN_MODEL_REVISION,
            compile_model=config.TURN_COMPILE_MODEL,
        )
        log.info("turn-detection model ready", extra={"model_id": config.TURN_MODEL_ID})
    except Exception as e:
        log.warning("turn detection unavailable, using the silence timer only", extra={"error": repr(e)})


def available() -> bool:
    return _detector is not None


def predict(audio: np.ndarray, prev_line: str, curr_line: str) -> dict:
    return _detector.predict(
        audio,
        prev_line=prev_line,
        curr_line=curr_line,
        sample_rate=config.SAMPLE_RATE,
        return_probs=True,
    )
