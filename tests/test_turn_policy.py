import pytest

from app.turn_policy import TurnAction, TurnPolicy, decide, is_turn_complete

POLICY = TurnPolicy(silence_ms=1500, debounce_ms=300, prob_threshold=0.5)


def _decide(**overrides):
    args = {
        "has_pending": True,
        "silence_ms": 500,
        "ms_since_last_check": 10_000,
        "model_available": True,
    }
    args.update(overrides)
    return decide(POLICY, **args)


def test_waits_when_nothing_is_pending():
    assert _decide(has_pending=False, silence_ms=5_000) is TurnAction.WAIT


@pytest.mark.parametrize("silence_ms", [0, 100, 299.9])
def test_waits_before_debounce_window(silence_ms):
    assert _decide(silence_ms=silence_ms) is TurnAction.WAIT


@pytest.mark.parametrize("silence_ms", [300, 800, 1499.9])
def test_checks_model_once_debounce_window_passes(silence_ms):
    assert _decide(silence_ms=silence_ms) is TurnAction.CHECK_MODEL


@pytest.mark.parametrize("since_check", [0, 150, 299.9])
def test_rate_limits_model_checks_to_one_per_debounce(since_check):
    assert _decide(silence_ms=900, ms_since_last_check=since_check) is TurnAction.WAIT


def test_checks_again_after_debounce_since_last_check():
    assert _decide(silence_ms=900, ms_since_last_check=300) is TurnAction.CHECK_MODEL


@pytest.mark.parametrize("model_available", [True, False])
@pytest.mark.parametrize("silence_ms", [1500, 1500.1, 60_000])
def test_timer_cap_flushes_regardless_of_model(silence_ms, model_available):
    assert _decide(silence_ms=silence_ms, model_available=model_available) is TurnAction.FLUSH_TIMEOUT


def test_timer_cap_wins_even_if_a_check_was_just_made():
    assert _decide(silence_ms=1500, ms_since_last_check=0) is TurnAction.FLUSH_TIMEOUT


@pytest.mark.parametrize("silence_ms", [300, 800, 1499])
def test_without_model_only_the_timer_can_end_a_turn(silence_ms):
    assert _decide(silence_ms=silence_ms, model_available=False) is TurnAction.WAIT


@pytest.mark.parametrize(
    ("prob", "expected"),
    [(0.0, False), (0.4999, False), (0.5, True), (0.93, True), (1.0, True)],
)
def test_threshold_is_inclusive(prob, expected):
    assert is_turn_complete(POLICY, prob) is expected


def test_from_config_reads_env_driven_settings(monkeypatch):
    from app import config

    monkeypatch.setattr(config, "SILENCE_MS", 900)
    monkeypatch.setattr(config, "TURN_DEBOUNCE_MS", 200)
    monkeypatch.setattr(config, "TURN_PROB_THRESHOLD", 0.7)

    assert TurnPolicy.from_config() == TurnPolicy(silence_ms=900, debounce_ms=200, prob_threshold=0.7)
