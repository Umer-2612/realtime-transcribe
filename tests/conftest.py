"""Stub the heavy model packages so tests never import torch or download weights.

app/model.py and app/turn_detector.py load their models at import time, so the
stubs have to be in sys.modules before any test imports from app.
"""

import sys
import types

import pytest


class FakeAutoModel:
    """Stands in for funasr.AutoModel. Tests set ``text`` to control output."""

    text = "<|en|><|NEUTRAL|><|Speech|><|withitn|>hello world"

    def __init__(self, *args, **kwargs):
        pass

    def generate(self, *args, **kwargs):
        return [{"text": FakeAutoModel.text}]


class FakeTurnDetector:
    """Stands in for vogent_turn.TurnDetector. Tests set ``prob`` per case."""

    prob = 0.0

    def __init__(self, *args, **kwargs):
        pass

    def predict(self, audio, **kwargs):
        return {"prob_endpoint": FakeTurnDetector.prob}


sys.modules.setdefault("funasr", types.SimpleNamespace(AutoModel=FakeAutoModel))
sys.modules.setdefault("vogent_turn", types.SimpleNamespace(TurnDetector=FakeTurnDetector))


@pytest.fixture
def fake_asr():
    original = FakeAutoModel.text
    yield FakeAutoModel
    FakeAutoModel.text = original


@pytest.fixture
def fake_turn_model():
    original = FakeTurnDetector.prob
    yield FakeTurnDetector
    FakeTurnDetector.prob = original
