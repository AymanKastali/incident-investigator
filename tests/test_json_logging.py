import json
import logging
import sys
from datetime import UTC, datetime, timedelta

import pytest
import structlog

from incident_investigator.json_logging import configure_logging


def _read_single_entry(capsys):
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    return json.loads(lines[0])


def _log_our_own():
    structlog.get_logger().error("it failed")


def _log_from_a_library():
    logging.getLogger("uvicorn.error").error("it failed")


@pytest.mark.parametrize("log", [_log_our_own, _log_from_a_library])
def test_every_entry_is_one_line_of_json(capsys, log):
    configure_logging(sys.stdout)

    log()

    entry = _read_single_entry(capsys)
    assert (entry["event"], entry["level"]) == ("it failed", "error")
    logged_at = datetime.fromisoformat(entry["timestamp"])
    assert abs(datetime.now(UTC) - logged_at) < timedelta(seconds=5)


def test_exceptions_stay_on_one_line(capsys):
    configure_logging(sys.stdout)

    try:
        int("broken")
    except ValueError:
        structlog.get_logger().exception("it failed")

    assert "Traceback" in _read_single_entry(capsys)["exception"]


@pytest.mark.parametrize("library", ["httpx", "httpx2", "mcp.server.mcpserver.server"])
def test_library_logs_of_every_request_are_silenced(capsys, library):
    configure_logging(sys.stdout)

    logging.getLogger(library).info("x")

    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("log", [_log_our_own, _log_from_a_library])
def test_entries_carry_what_was_bound_to_the_context(capsys, log):
    configure_logging(sys.stdout)

    with structlog.contextvars.bound_contextvars(step="planner"):
        log()

    assert _read_single_entry(capsys)["step"] == "planner"


@pytest.mark.parametrize("log", [_log_our_own, _log_from_a_library])
def test_logs_can_go_to_another_output(capsys, log):
    configure_logging(sys.stderr)

    log()

    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err)["event"] == "it failed"
