"""The source tools as an HTTP service: the five tools, the token check and the health route."""

import secrets
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus
from typing import TYPE_CHECKING, Annotated

from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import AfterValidator, AwareDatetime, Field
from starlette.datastructures import Headers
from starlette.responses import Response

from incident_investigator.source_tools import (
    Service,
    deploys,
    logs,
    metrics,
    provider_status,
)
from incident_investigator.source_tools.logs import LogLevel
from incident_investigator.source_tools.period import LONGEST_PERIOD_HOURS, Period
from incident_investigator.source_tools.tool_answer import MISSING_DATA_KEY, ToolAnswer
from incident_investigator.source_tools.tool_server import ToolServer

if TYPE_CHECKING:
    import httpx2
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.types import ASGIApp, Receive, Scope, Send

# The service name and port in compose.yaml. Its healthcheck uses the port too.
HTTP_PORT = 8000
_ALLOWED_HOST = f"source-tools:{HTTP_PORT}"
_HEALTH_PATH = "/health"


@dataclass(frozen=True)
class Sources:
    """Where the tools look."""

    loki: httpx2.AsyncClient
    prometheus: httpx2.AsyncClient
    provider: httpx2.AsyncClient
    deploys_connection_string: str


def _refuse_control_characters(text: str) -> str:
    has_control_character = any(unicodedata.category(character) == "Cc" for character in text)
    if has_control_character:
        message = "must not contain control characters, such as a line break"
        raise ValueError(message)
    return text


# Defined here because the MCP library reads them while the program runs.
_Start = Annotated[
    AwareDatetime,
    Field(description="Start of the period, with a time zone, such as 2026-12-24T06:00:00Z."),
]
_End = Annotated[
    AwareDatetime | None,
    Field(
        description="End of the period, with a time zone,"
        f" at most {LONGEST_PERIOD_HOURS} hours after the start."
        " Leave it out for a period that runs until now."
    ),
]
_Level = Annotated[
    LogLevel | None, Field(description="Only lines of this level. Leave it out for every level.")
]
_SearchText = Annotated[
    str,
    Field(min_length=1, max_length=200),
    AfterValidator(_refuse_control_characters),
]
_Text = Annotated[
    _SearchText | None,
    Field(description="Only lines that contain exactly this text. Upper and lower case differ."),
]


def create_app(sources: Sources, token: str) -> Starlette:
    """Build the service. Every request but the health check must carry the token."""
    server = ToolServer("source-tools")
    _add_tools(server, sources)

    @server.custom_route(_HEALTH_PATH, methods=["GET"])
    async def health(_request: Request) -> Response:
        """Answer 200 while the service is running, whatever state the sources are in."""
        return Response()

    app = server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(allowed_hosts=[_ALLOWED_HOST]),
    )
    app.add_middleware(_TokenCheck, token=token)
    return app


def _add_tools(server: ToolServer, sources: Sources) -> None:
    read_only_tool = server.tool(
        annotations=ToolAnnotations(read_only_hint=True), structured_output=False
    )

    @read_only_tool
    async def count_log_events(service: Service, start: _Start, end: _End = None) -> CallToolResult:
        """Count each different log event of a service, with its level, most frequent first.

        Use it first, to see what is unusual without knowing what to search for.
        """
        answer = await logs.count_log_events(sources.loki, service, _past_period(start, end))
        return _to_tool_result(answer)

    @read_only_tool
    async def search_logs(
        service: Service, start: _Start, end: _End = None, level: _Level = None, text: _Text = None
    ) -> CallToolResult:
        """Count the log lines of a service that match, and show the 10 oldest.

        Use it to see when a problem started and to get exact lines to quote.
        """
        period = _past_period(start, end)
        answer = await logs.search_logs(sources.loki, service, period, level, text)
        return _to_tool_result(answer)

    @read_only_tool
    async def get_request_metrics(
        service: Service, start: _Start, end: _End = None
    ) -> CallToolResult:
        """Show how many requests a service handled, how many failed and how long they took.

        The period is split into at most 10 steps. Use it to see when failures or delays began.
        """
        period = _past_period(start, end)
        answer = await metrics.get_request_metrics(sources.prometheus, service, period)
        return _to_tool_result(answer)

    @read_only_tool
    async def list_deploys(start: _Start, end: _End = None) -> CallToolResult:
        """List the deploys of checkout and payments, newest first.

        Use it to see whether a problem began after a new version went live.
        """
        period = _past_period(start, end)
        answer = await deploys.list_deploys(sources.deploys_connection_string, period)
        return _to_tool_result(answer)

    @read_only_tool
    async def get_provider_status() -> CallToolResult:
        """Read what the payment provider's public status page says now.

        Use it when payments fail because of the provider. The page can be late or wrong.
        """
        answer = await provider_status.get_provider_status(sources.provider)
        return _to_tool_result(answer)


def _past_period(start: datetime, end: datetime | None) -> Period:
    return Period.from_arguments(start, end, now=datetime.now(UTC))


def _to_tool_result(answer: ToolAnswer) -> CallToolResult:
    """Send the missing data next to the text, so that the client need not read the wording."""
    return CallToolResult(
        content=[TextContent(type="text", text=answer.text)],
        _meta={MISSING_DATA_KEY: list(answer.missing_data)},
    )


class _TokenCheck:
    """Middleware that answers 401 to a request without the token."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self._app = app
        self._expected_authorization = f"Bearer {token}".encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self._is_allowed(scope):
            await self._app(scope, receive, send)
            return
        refusal = Response(
            status_code=HTTPStatus.UNAUTHORIZED, headers={"WWW-Authenticate": "Bearer"}
        )
        await refusal(scope, receive, send)

    def _is_allowed(self, scope: Scope) -> bool:
        is_server_event = scope["type"] == "lifespan"
        # A server event has no path.
        is_health_check = scope.get("path") == _HEALTH_PATH
        if is_server_event or is_health_check:
            return True
        authorization = Headers(scope=scope).get("authorization", "")
        # In bytes, because compare_digest refuses text that is not ASCII. Headers are Latin-1.
        return secrets.compare_digest(authorization.encode("latin-1"), self._expected_authorization)
