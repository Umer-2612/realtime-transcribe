"""End-of-turn decision logic, kept free of I/O so it can be unit-tested.

The watchdog in app/handler.py polls this every tick. Once RMS silence has
held for ``debounce_ms`` it asks for a turn-detection model call (at most once
per ``debounce_ms``), and ``silence_ms`` is the hard cap that commits the turn
no matter what the model says or whether it loaded at all.
"""

from dataclasses import dataclass
from enum import Enum

from app import config


class TurnAction(Enum):
    WAIT = "wait"
    CHECK_MODEL = "check_model"
    FLUSH_TIMEOUT = "silence_timeout"


@dataclass(frozen=True)
class TurnPolicy:
    silence_ms: float
    debounce_ms: float
    prob_threshold: float

    @classmethod
    def from_config(cls) -> "TurnPolicy":
        return cls(
            silence_ms=config.SILENCE_MS,
            debounce_ms=config.TURN_DEBOUNCE_MS,
            prob_threshold=config.TURN_PROB_THRESHOLD,
        )


def decide(
    policy: TurnPolicy,
    *,
    has_pending: bool,
    silence_ms: float,
    ms_since_last_check: float,
    model_available: bool,
) -> TurnAction:
    """Pick what the watchdog should do on this tick.

    ``has_pending`` is false when nothing has been said since the last commit,
    in which case there is no turn to end.
    """
    if not has_pending:
        return TurnAction.WAIT
    if silence_ms >= policy.silence_ms:
        return TurnAction.FLUSH_TIMEOUT
    if not model_available or silence_ms < policy.debounce_ms:
        return TurnAction.WAIT
    if ms_since_last_check < policy.debounce_ms:
        return TurnAction.WAIT
    return TurnAction.CHECK_MODEL


def is_turn_complete(policy: TurnPolicy, prob_endpoint: float) -> bool:
    return prob_endpoint >= policy.prob_threshold
