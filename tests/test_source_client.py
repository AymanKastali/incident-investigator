import asyncio
from contextlib import asynccontextmanager

import httpx2
import pytest
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent

from incident_investigator.investigation.source_client import (
    CheckedAnswer,
    SourceTools,
    ToolFailedError,
    create_http_client,
)
from incident_investigator.source_tools.tool_answer import MISSING_DATA_KEY

pytestmark = pytest.mark.anyio

URL = "http://source-tools:8000/mcp"
UNREACHABLE = "source-tools could not be reached or gave no readable answer"


@asynccontextmanager
async def source_tools(tool):
    """Serve one function as the tool "ask"."""
    server = MCPServer("fake", log_level=None)
    server.tool(name="ask", structured_output=False)(tool)
    app = server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(allowed_hosts=["source-tools:8000"]),
    )
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app)) as http,
    ):
        yield SourceTools(http, URL)


def _answer(**result):
    return CallToolResult(content=[TextContent(type="text", text="the text")], **result)


@pytest.mark.parametrize("missing_data", [["a gap", "another"], []])
async def test_returns_the_text_and_the_missing_data(missing_data):
    async def ask() -> CallToolResult:
        return _answer(_meta={MISSING_DATA_KEY: missing_data})

    async with source_tools(ask) as tools:
        assert await tools.call("ask", {}) == CheckedAnswer("the text", missing_data)


@pytest.mark.parametrize(
    "result",
    [{}, {"_meta": {MISSING_DATA_KEY: "a gap"}}, {"_meta": {MISSING_DATA_KEY: [1, 2]}}],
    ids=["absent", "a string", "numbers"],
)
async def test_unreadable_missing_data_is_none(result):
    async def ask() -> CallToolResult:
        return _answer(**result)

    async with source_tools(ask) as tools:
        assert await tools.call("ask", {}) == CheckedAnswer("the text", None)


async def test_leaves_out_arguments_without_a_value():
    async def ask(service: str, level: str = "not sent") -> CallToolResult:
        return CallToolResult(content=[TextContent(type="text", text=f"{service}, {level}")])

    async with source_tools(ask) as tools:
        answer = await tools.call("ask", {"service": "payments", "level": None})

    assert answer.text == "payments, not sent"


async def test_a_tool_error_keeps_the_words_of_the_tool():
    async def ask() -> CallToolResult:
        return _answer(is_error=True)

    async with source_tools(ask) as tools:
        with pytest.raises(ToolFailedError) as caught:
            await tools.call("ask", {})

    assert str(caught.value) == "the text"


async def test_a_raised_tool_error_is_a_failed_tool():
    async def ask() -> CallToolResult:
        message = "Could not check the logs"
        raise ToolError(message)

    async with source_tools(ask) as tools:
        with pytest.raises(ToolFailedError, match="Could not check the logs"):
            await tools.call("ask", {})


async def test_an_answer_without_text_is_unreadable():
    async def ask() -> CallToolResult:
        return CallToolResult(content=[])

    async with source_tools(ask) as tools:
        with pytest.raises(ToolFailedError) as caught:
            await tools.call("ask", {})

    assert str(caught.value) == UNREACHABLE


def _refuse_connection(_request):
    message = f"no connection to {URL}"
    raise httpx2.ConnectError(message)


@pytest.mark.parametrize(
    "handler",
    [
        _refuse_connection,
        lambda _: httpx2.Response(401),
        lambda _: httpx2.Response(500),
        lambda _: httpx2.Response(200, html="<html></html>"),
    ],
    ids=["refused", "401", "500", "html"],
)
async def test_an_unreachable_server_is_a_failed_tool(handler):
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
        with pytest.raises(ToolFailedError) as caught:
            await SourceTools(http, URL).call("ask", {})

    assert str(caught.value) == UNREACHABLE


async def test_a_slow_tool_is_a_failed_tool(monkeypatch):
    monkeypatch.setattr(
        "incident_investigator.investigation.source_client._TIME_LIMIT_SECONDS", 0.1
    )

    async def ask() -> CallToolResult:
        await asyncio.sleep(60)
        return _answer()

    async with source_tools(ask) as tools:
        with pytest.raises(ToolFailedError) as caught:
            await tools.call("ask", {})

    assert str(caught.value) == "source-tools gave no answer within 0.1 seconds"


async def test_a_cancelled_call_is_not_a_failed_tool():
    is_waiting = asyncio.Event()

    async def ask() -> CallToolResult:
        is_waiting.set()
        await asyncio.sleep(60)
        return _answer()

    async with source_tools(ask) as tools:
        call = asyncio.create_task(tools.call("ask", {}))
        await is_waiting.wait()
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call


async def test_the_http_client_sends_the_token():
    async with create_http_client("the-token") as http:
        assert http.headers["authorization"] == "Bearer the-token"
        assert http.timeout == httpx2.Timeout(10)
