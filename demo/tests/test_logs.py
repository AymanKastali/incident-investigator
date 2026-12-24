import json
import logging
import time
from datetime import UTC, datetime, timedelta

import pytest
import structlog

from payment_demo.logs import configure_logging, milliseconds_since


def _read_single_entry(capsys):
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    return json.loads(lines[0])


def test_events_are_json_with_time_level_and_service(capsys):
    configure_logging("checkout")

    structlog.get_logger().info("order paid", order_id="1")

    entry = _read_single_entry(capsys)
    assert entry["event"] == "order paid"
    assert entry["level"] == "info"
    assert entry["service"] == "checkout"
    assert entry["order_id"] == "1"
    logged_at = datetime.fromisoformat(entry["timestamp"])
    assert logged_at.utcoffset() == timedelta(0)
    assert abs(datetime.now(UTC) - logged_at) < timedelta(seconds=5)


def test_library_logs_use_the_same_format(capsys):
    configure_logging("checkout")

    logging.getLogger("uvicorn.error").error("x")

    entry = _read_single_entry(capsys)
    assert entry["event"] == "x"
    assert entry["level"] == "error"
    assert entry["service"] == "checkout"


def test_exceptions_stay_on_one_line(capsys):
    configure_logging("checkout")

    try:
        int("broken")
    except ValueError:
        structlog.get_logger().exception("it failed")

    entry = _read_single_entry(capsys)
    assert entry["event"] == "it failed"
    assert "Traceback" in entry["exception"]
    assert "ValueError: invalid literal" in entry["exception"]


@pytest.mark.parametrize("library", ["httpx2", "psycopg.pool"])
def test_library_logs_of_every_request_are_silenced(capsys, library):
    configure_logging("checkout")

    logging.getLogger(library).info("x")

    assert capsys.readouterr().out == ""


def test_milliseconds_since_a_start_time():
    a_second_ago = time.perf_counter() - 1

    assert 1000 <= milliseconds_since(a_second_ago) < 1500
