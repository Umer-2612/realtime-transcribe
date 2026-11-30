import json
import logging

from app.log import JsonFormatter, setup


def _record(**extra):
    record = logging.makeLogRecord({"name": "app.handler", "levelno": logging.INFO, "levelname": "INFO",
                                    "msg": "final %s", "args": ("ok",)})
    for key, value in extra.items():
        setattr(record, key, value)
    return record


def test_json_formatter_emits_one_object_with_extra_fields():
    line = JsonFormatter().format(_record(conn_id=3, reason="turn_complete"))
    payload = json.loads(line)

    assert payload["msg"] == "final ok"
    assert payload["level"] == "info"
    assert payload["logger"] == "app.handler"
    assert payload["conn_id"] == 3
    assert payload["reason"] == "turn_complete"
    assert payload["ts"].endswith("Z")


def test_json_formatter_includes_exception():
    try:
        raise ValueError("bad")
    except ValueError:
        import sys

        record = _record()
        record.exc_info = sys.exc_info()

    payload = json.loads(JsonFormatter().format(record))
    assert "ValueError: bad" in payload["exc"]


def test_setup_picks_formatter_from_argument():
    root = logging.getLogger()
    saved = root.handlers[:], root.level
    try:
        setup(level="debug", fmt="json")
        assert isinstance(root.handlers[0].formatter, JsonFormatter)
        assert root.level == logging.DEBUG
        setup(level="info", fmt="text")
        assert not isinstance(root.handlers[0].formatter, JsonFormatter)
    finally:
        root.handlers[:], level = saved
        root.setLevel(level)
