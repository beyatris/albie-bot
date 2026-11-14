import json
import logging

from albie.log import JsonFormatter, setup_logging


def _record(msg="hello", level=logging.INFO, **extra):
    record = logging.LogRecord("albie.test", level, __file__, 1, msg, None, None)
    for k, v in extra.items():
        setattr(record, k, v)
    return record


def test_formats_json_with_extras():
    line = JsonFormatter().format(_record(user_id=111, update_id=5))
    data = json.loads(line)
    assert data["msg"] == "hello"
    assert data["level"] == "INFO"
    assert data["logger"] == "albie.test"
    assert data["user_id"] == 111 and data["update_id"] == 5
    assert "args" not in data and "taskName" not in data


def test_journald_prefix_sets_priority():
    line = JsonFormatter(journald_prefix=True).format(_record(level=logging.ERROR))
    assert line.startswith("<3>{")


def test_exception_included():
    try:
        raise ValueError("bad")
    except ValueError:
        import sys

        record = logging.LogRecord("x", logging.ERROR, __file__, 1, "oops", None, sys.exc_info())
    assert "ValueError: bad" in json.loads(JsonFormatter().format(record))["exc"]


def test_httpx_is_quiet_so_token_urls_are_not_logged():
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    try:
        setup_logging("DEBUG")
        assert logging.getLogger("httpx").level == logging.WARNING
    finally:
        root.handlers[:] = saved_handlers
        root.setLevel(saved_level)
