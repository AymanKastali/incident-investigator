"""Calls one source tool over MCP."""

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING

import httpx2
import structlog
from mcp import Client, MCPError
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult, TextContent
from pydantic import TypeAdapter, ValidationError

from incident_investigator.source_tools.tool_answer import MISSING_DATA_KEY

if TYPE_CHECKING:
    from collections.abc import Mapping

_TIME_LIMIT_SECONDS = 10

_MISSING_DATA_VALIDATOR = TypeAdapter(list[str])

logger = structlog.get_logger()


class ToolFailedError(Exception):
    """A tool gave no usable answer. The message can be shown in a gap."""


@dataclass(frozen=True)
class CheckedAnswer:
    """What a tool returned. Without readable missing data, nobody knows whether data is missing."""

    text: str
    missing_data: list[str] | None


def create_http_client(token: str) -> httpx2.AsyncClient:
    """Return a client that may call the source tools. The caller closes it."""
    return httpx2.AsyncClient(
        headers={"Authorization": f"Bearer {token}"}, timeout=_TIME_LIMIT_SECONDS
    )


class SourceTools:
    """The tools of the source-tools service."""

    def __init__(self, http: httpx2.AsyncClient, url: str) -> None:
        self._http = http
        self._url = url

    async def call(self, tool: str, arguments: Mapping[str, str | None]) -> CheckedAnswer:
        """Call a tool, without the arguments that are None. Raises ToolFailedError."""
        given_arguments = {name: value for name, value in arguments.items() if value is not None}
        try:
            async with asyncio.timeout(_TIME_LIMIT_SECONDS):
                result = await self._call_over_new_connection(tool, given_arguments)
        except TimeoutError:
            logger.warning("source-tools gave no answer in time", tool=tool)
            message = f"source-tools gave no answer within {_TIME_LIMIT_SECONDS} seconds"
            raise ToolFailedError(message) from None
        except (ExceptionGroup, MCPError, httpx2.HTTPError) as error:
            # Not the error's own message, because it can contain the address.
            logger.warning(
                "source-tools could not be used", tool=tool, errors=_names_of_errors(error)
            )
            raise _unreadable_answer() from None
        text = _text_of(result)
        if result.is_error:
            raise ToolFailedError(text)
        return CheckedAnswer(text, _missing_data_of(result))

    async def _call_over_new_connection(
        self, tool: str, arguments: dict[str, str]
    ) -> CallToolResult:
        # A connection per call, so that an interruption costs one answer and not all later ones.
        transport = streamable_http_client(self._url, http_client=self._http)
        async with Client(transport) as client:
            return await client.call_tool(tool, arguments)


def _unreadable_answer() -> ToolFailedError:
    return ToolFailedError("source-tools could not be reached or gave no readable answer")


def _names_of_errors(error: Exception) -> list[str]:
    if isinstance(error, ExceptionGroup):
        return [name for inner_error in error.exceptions for name in _names_of_errors(inner_error)]
    return [type(error).__name__]


def _text_of(result: CallToolResult) -> str:
    match result.content:
        case [TextContent(text=text)]:
            return text
        case _:
            raise _unreadable_answer()


def _missing_data_of(result: CallToolResult) -> list[str] | None:
    sent_fields = result.meta or {}
    try:
        return _MISSING_DATA_VALIDATOR.validate_python(sent_fields.get(MISSING_DATA_KEY))
    except ValidationError:
        return None
