import asyncio
import urllib.request

import pytest
import websockets
from prometheus_client import REGISTRY
from test_handler import _speak_then_wait_for_final

import main
from app import turn_detector


def _value(name, **labels):
    return REGISTRY.get_sample_value(name, labels) or 0.0


@pytest.fixture
def fast_timings(monkeypatch):
    from app import config

    monkeypatch.setattr(config, "SILENCE_MS", 900)
    monkeypatch.setattr(config, "TURN_DEBOUNCE_MS", 200)


def _get(path):
    async def run():
        async with websockets.serve(main.handle, "127.0.0.1", 0, process_request=main.process_request) as server:
            port = server.sockets[0].getsockname()[1]
            url = f"http://127.0.0.1:{port}{path}"
            return await asyncio.to_thread(_fetch, url)

    return asyncio.run(run())


def _fetch(url):
    # Read and close inside the thread so the server is not left waiting on
    # an open HTTP connection when it shuts down.
    with urllib.request.urlopen(url, timeout=5) as resp:
        return resp.status, resp.headers["Content-Type"], resp.read().decode()


def test_health_endpoint():
    status, ctype, body = _get("/health")
    assert status == 200
    assert ctype == "application/json"
    assert '"status":"ok"' in body


def test_metrics_endpoint_exposes_turn_metrics():
    status, ctype, body = _get("/metrics")
    assert status == 200
    assert ctype.startswith("text/plain")
    for name in ("turn_check_latency_seconds_bucket", "turn_fallback_total", "turns_committed_total",
                 "active_connections"):
        assert name in body


def test_missing_model_counts_as_fallback(monkeypatch, fast_timings):
    monkeypatch.setattr(turn_detector, "_detector", None)
    before = _value("turn_fallback_total", reason="model_unavailable")
    committed = _value("turns_committed_total", reason="silence_timeout")

    asyncio.run(_speak_then_wait_for_final())

    assert _value("turn_fallback_total", reason="model_unavailable") == before + 1
    assert _value("turns_committed_total", reason="silence_timeout") == committed + 1


def test_model_end_records_latency_and_no_fallback(monkeypatch, fast_timings, fake_turn_model):
    fake_turn_model.prob = 0.9
    monkeypatch.setattr(turn_detector, "_detector", fake_turn_model())
    checks = _value("turn_check_latency_seconds_count")
    hard_cap = _value("turn_fallback_total", reason="hard_cap")
    committed = _value("turns_committed_total", reason="turn_complete")

    asyncio.run(_speak_then_wait_for_final())

    assert _value("turn_check_latency_seconds_count") == checks + 1
    assert _value("turn_fallback_total", reason="hard_cap") == hard_cap
    assert _value("turns_committed_total", reason="turn_complete") == committed + 1


def test_model_saying_continue_counts_hard_cap(monkeypatch, fast_timings, fake_turn_model):
    fake_turn_model.prob = 0.1
    monkeypatch.setattr(turn_detector, "_detector", fake_turn_model())
    before = _value("turn_fallback_total", reason="hard_cap")

    asyncio.run(_speak_then_wait_for_final())

    assert _value("turn_fallback_total", reason="hard_cap") == before + 1
    assert _value("turn_check_latency_seconds_count") > 0


def test_inference_error_is_counted(monkeypatch, fast_timings):
    class Broken:
        def predict(self, *args, **kwargs):
            raise RuntimeError("boom")

    monkeypatch.setattr(turn_detector, "_detector", Broken())
    before = _value("turn_fallback_total", reason="inference_error")

    asyncio.run(_speak_then_wait_for_final())

    assert _value("turn_fallback_total", reason="inference_error") > before
