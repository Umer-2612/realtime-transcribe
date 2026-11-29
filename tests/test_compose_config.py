from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_compose_healthcheck_probes_health_endpoint():
    text = (ROOT / "docker-compose.yml").read_text()
    for snippet in ("healthcheck:", "http://127.0.0.1:8765/health", "start_period:", "HF_TOKEN"):
        assert snippet in text
