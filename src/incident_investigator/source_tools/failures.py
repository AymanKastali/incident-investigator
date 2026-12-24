"""Turns the failure of a source into a tool error that says what could not be checked."""

import asyncio
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

import httpx2
import psycopg
import structlog
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import ValidationError

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

# For one whole tool call, however many requests it makes.
TIME_LIMIT_SECONDS = 5

logger = structlog.get_logger()


class CouldNotCheckError(ToolError):
    """A source failed. The message names it and the reason, but no address."""


class UnreadableAnswerError(Exception):
    """A source answered with something that is not what it should be."""


@asynccontextmanager
async def checking(source: str) -> AsyncGenerator[None]:
    """Limit the time of a tool call, and raise CouldNotCheckError if its source fails."""
    try:
        async with asyncio.timeout(TIME_LIMIT_SECONDS):
            yield
    except (
        TimeoutError,
        httpx2.HTTPError,
        psycopg.Error,
        ValidationError,
        UnreadableAnswerError,
    ) as error:
        reason = _reason_for(error)
        # Not the error's own message, because it can contain the query.
        logger.warning(
            "source could not be checked", source=source, reason=reason, error=type(error).__name__
        )
        message = f"Could not check {source}: {reason}"
        raise CouldNotCheckError(message) from error


def _reason_for(error: Exception) -> str:
    match error:
        case TimeoutError() | httpx2.TimeoutException() | psycopg.errors.QueryCanceled():
            return f"no answer within {TIME_LIMIT_SECONDS} seconds"
        case httpx2.HTTPStatusError():
            return f"it answered with status {error.response.status_code}"
        case httpx2.HTTPError():
            return "it could not be reached"
        case psycopg.OperationalError():
            return "it could not be reached or refused the login"
        case psycopg.Error():
            return "it refused the query"
        case _:
            return "its answer could not be read"
