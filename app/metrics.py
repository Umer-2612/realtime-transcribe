"""Prometheus metrics, served on GET /metrics by main.py."""

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

TURN_CHECK_LATENCY = Histogram(
    "turn_check_latency_seconds",
    "Wall time of one turn-detection model call, including executor queueing.",
    buckets=(0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.15, 0.25, 0.5, 1.0, 2.5),
)

TURN_FALLBACK = Counter(
    "turn_fallback_total",
    "Turns the model did not end. reason=model_unavailable: no model loaded, "
    "timer only. reason=hard_cap: model kept saying continue until SILENCE_MS. "
    "reason=inference_error: a model call raised.",
    ["reason"],
)

TURNS_COMMITTED = Counter(
    "turns_committed_total",
    "Final transcripts sent, by what triggered them.",
    ["reason"],
)

ACTIVE_CONNECTIONS = Gauge("active_connections", "Open WebSocket sessions.")


def render() -> tuple[bytes, str]:
    return generate_latest(), CONTENT_TYPE_LATEST
