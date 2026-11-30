import importlib
import sys

import pytest

from app import config


@pytest.fixture
def reload_detector(monkeypatch):
    """Re-import app.turn_detector under patched conditions, then restore it."""
    import app.turn_detector as td

    def _reload():
        return importlib.reload(td)

    yield _reload
    monkeypatch.undo()
    importlib.reload(td)


def test_loads_when_package_and_weights_are_available(reload_detector):
    assert reload_detector().available() is True


def test_falls_back_when_package_is_missing(monkeypatch, reload_detector):
    monkeypatch.setitem(sys.modules, "vogent_turn", None)  # import raises ImportError
    assert reload_detector().available() is False


def test_falls_back_when_gated_download_fails(monkeypatch, reload_detector, fake_turn_model):
    def refuse(*args, **kwargs):
        raise OSError("401 Client Error: gated repo, access not granted")

    monkeypatch.setattr(fake_turn_model, "__init__", refuse)
    assert reload_detector().available() is False


def test_disabled_by_config_skips_loading(monkeypatch, reload_detector):
    monkeypatch.setattr(config, "TURN_DETECTION_ENABLED", False)
    assert reload_detector().available() is False
