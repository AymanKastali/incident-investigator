import asyncio

import httpx2
import psycopg
import pytest
from pydantic import TypeAdapter, ValidationError
from structlog.testing import capture_logs

from incident_investigator.source_tools import failures
from incident_investigator.source_tools.failures import (
    CouldNotCheckError,
    UnreadableAnswerError,
    checking,
)

pytestmark = pytest.mark.anyio

ADDRESS = "http://loki:3100/query?text=secret"
REQUEST = httpx2.Request("GET", ADDRESS)


def _validation_error():
    with pytest.raises(ValidationError) as caught:
        TypeAdapter(int).validate_python(ADDRESS)
    return caught.value


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (TimeoutError(ADDRESS), "no answer within 5 seconds"),
        (httpx2.ReadTimeout(ADDRESS), "no answer within 5 seconds"),
        (psycopg.errors.QueryCanceled(ADDRESS), "no answer within 5 seconds"),
        (
            httpx2.HTTPStatusError(ADDRESS, request=REQUEST, response=httpx2.Response(503)),
            "it answered with status 503",
        ),
        (httpx2.ConnectError(ADDRESS), "it could not be reached"),
        (psycopg.OperationalError(ADDRESS), "it could not be reached or refused the login"),
        (psycopg.errors.InsufficientPrivilege(ADDRESS), "it refused the query"),
        (_validation_error(), "its answer could not be read"),
        (UnreadableAnswerError(ADDRESS), "its answer could not be read"),
    ],
    ids=lambda value: type(value).__name__ if isinstance(value, Exception) else "",
)
async def test_a_source_failure_becomes_a_failed_check(error, reason):
    with capture_logs() as entries, pytest.raises(CouldNotCheckError) as caught:
        async with checking("the logs"):
            raise error

    assert str(caught.value) == f"Could not check the logs: {reason}"
    assert entries == [
        {
            "event": "source could not be checked",
            "log_level": "warning",
            "source": "the logs",
            "reason": reason,
            "error": type(error).__name__,
        }
    ]


async def test_stops_waiting_at_the_limit(monkeypatch):
    monkeypatch.setattr(failures, "TIME_LIMIT_SECONDS", 0.01)

    with pytest.raises(CouldNotCheckError, match="no answer within"):
        async with checking("the logs"):
            await asyncio.sleep(5)


async def test_an_error_of_our_own_passes_through():
    bug = RuntimeError("a bug")

    with pytest.raises(RuntimeError, match="a bug"):
        async with checking("the logs"):
            raise bug
