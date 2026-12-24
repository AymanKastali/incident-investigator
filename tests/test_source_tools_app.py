import asyncio
import json
import sys
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from incident_investigator.json_logging import configure_logging
from incident_investigator.source_tools.app import Sources, create_app
from incident_investigator.source_tools.tool_answer import MISSING_DATA_KEY

pytestmark = pytest.mark.anyio

BASE_URL = "http://source-tools:8000"
TOKEN = "correct-token"
AUTHORIZED = {"Authorization": f"Bearer {TOKEN}"}
UNREACHABLE_DATABASE = "host=127.0.0.1 port=1 user=investigator_reader"

NOW = datetime.now(UTC)
PERIOD = {"start": (NOW - timedelta(minutes=10)).isoformat()}
LOGS = {"service": "payments", **PERIOD}


def answer_loki(request):
    logged_at = str(int(NOW.timestamp()) * 10**9)
    if request.url.path.endswith("query_range"):
        values = [[logged_at, "a log line"]]
        result = [{"stream": {"detected_level": "info"}, "values": values}]
    else:
        result = [{"metric": {"event": "x", "detected_level": "info"}, "value": [0, "1"]}]
    return httpx2.Response(200, json={"data": {"result": result}})


def answer_prometheus(_request):
    return httpx2.Response(200, json={"data": {"result": []}})


def answer_provider(_request):
    async def body():
        yield b'{"status": "operational", "message": "fine", "since": null}'

    return httpx2.Response(200, content=body())


def refuse_connection(_request):
    message = "refused"
    raise httpx2.ConnectError(message)


def make_app(
    loki=answer_loki,
    prometheus=answer_prometheus,
    provider=answer_provider,
    deploys=UNREACHABLE_DATABASE,
):
    def client(handler):
        return httpx2.AsyncClient(transport=httpx2.MockTransport(handler), base_url="http://source")

    return create_app(Sources(client(loki), client(prometheus), client(provider), deploys), TOKEN)


@asynccontextmanager
async def http_client(app, **headers):
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app), base_url=BASE_URL, headers=headers
        ) as http,
    ):
        yield http


@asynccontextmanager
async def mcp_client(**sources):
    async with (
        http_client(make_app(**sources), **AUTHORIZED) as http,
        Client(streamable_http_client(f"{BASE_URL}/mcp", http_client=http)) as client,
    ):
        yield client


def text_of(result):
    (content,) = result.content
    return content.text


async def error_from(client, tool, arguments):
    result = await client.call_tool(tool, arguments)
    assert result.is_error
    return text_of(result)


async def test_offers_exactly_five_read_only_tools():
    async with mcp_client() as client:
        tools = (await client.list_tools()).tools
        capabilities = client.server_capabilities
        resources = (await client.list_resources()).resources if capabilities.resources else []
        prompts = (await client.list_prompts()).prompts if capabilities.prompts else []

    assert {tool.name for tool in tools} == {
        "count_log_events",
        "search_logs",
        "get_request_metrics",
        "list_deploys",
        "get_provider_status",
    }
    for tool in tools:
        assert tool.annotations.read_only_hint is True
        assert tool.description
        assert tool.output_schema is None
    assert resources == []
    assert prompts == []


@pytest.mark.parametrize(
    ("tool", "arguments", "first_words"),
    [
        ("count_log_events", LOGS, "Log events of payments from "),
        ("search_logs", LOGS, "Log lines of payments from "),
        ("get_request_metrics", LOGS, "Requests of payments from "),
        ("list_deploys", PERIOD, "Deploys of checkout and payments from "),
        ("get_provider_status", {}, "Status page of the payment provider, read at "),
    ],
)
async def test_each_tool_answers(demo_reader_url, tool, arguments, first_words):
    async with mcp_client(deploys=demo_reader_url) as client:
        result = await client.call_tool(tool, arguments)

    assert not result.is_error
    assert text_of(result).startswith(first_words)
    assert MISSING_DATA_KEY in result.meta
    assert isinstance(result.meta[MISSING_DATA_KEY], list)


async def test_sends_missing_data():
    async with mcp_client() as client:
        result = await client.call_tool("get_request_metrics", LOGS)

    (missing,) = result.meta[MISSING_DATA_KEY]
    assert missing.startswith("The metrics of payments are incomplete in 10 of 10 steps, from ")


async def test_passes_every_argument_on():
    queries = []

    def loki(request):
        queries.append(request.url.params["query"])
        return answer_loki(request)

    # Text that is itself JSON must arrive as text.
    arguments = {**LOGS, "end": NOW.isoformat(), "level": "error", "text": '{"a": 1}'}
    async with mcp_client(loki=loki) as client:
        result = await client.call_tool("search_logs", arguments)

    assert not result.is_error
    filters = r'{service="payments"} | detected_level="error" |= "{\"a\": 1}"'
    assert filters in queries


@pytest.mark.parametrize("path", ["/mcp", "/unknown"])
@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong"},
        {"Authorization": f"Basic {TOKEN}"},
        {"Authorization": "Bearer é".encode()},
    ],
    ids=["missing", "wrong", "basic", "non-ascii"],
)
async def test_refuses_a_missing_or_wrong_token(path, headers):
    async with http_client(make_app()) as http:
        response = await http.post(path, headers=headers, json={})

    assert response.status_code == 401


async def test_health_needs_no_token():
    app = make_app(loki=refuse_connection, prometheus=refuse_connection, provider=refuse_connection)
    async with http_client(app) as http:
        assert (await http.get("/health")).status_code == 200


@pytest.mark.parametrize(
    ("header", "status_code"),
    [({"Host": "evil.example"}, 421), ({"Origin": "http://evil.example"}, 403)],
)
async def test_refuses_an_unexpected_host_or_origin(header, status_code):
    async with http_client(make_app(), **AUTHORIZED) as http:
        response = await http.post("/mcp", headers=header, json={})

    assert response.status_code == status_code


@pytest.mark.parametrize(
    ("changed", "explanation"),
    [
        ({"service": "provider"}, "service"),
        ({"start": "2026-12-24T06:00:00"}, "start"),
        ({"start": (NOW - timedelta(hours=25)).isoformat()}, "at most 24 hours"),
        ({"text": "a\x00b"}, "control characters"),
        ({"text": "a\nb"}, "control characters"),
        ({"text": ""}, "text"),
        ({"text": "a" * 201}, "200 characters"),
    ],
)
async def test_a_refused_argument_says_what_is_allowed(changed, explanation):
    async with mcp_client() as client:
        message = await error_from(client, "search_logs", {**LOGS, **changed})

    assert message.startswith("Refused: ")
    assert explanation in message


async def test_a_failed_source_is_an_error():
    async with mcp_client(loki=refuse_connection) as client:
        message = await error_from(client, "search_logs", LOGS)

    assert message == "Could not check the logs: it could not be reached"


async def test_refuses_a_ninth_call():
    waiting = 0
    all_wait = asyncio.Event()
    may_answer = asyncio.Event()

    async def slow_provider(request):
        nonlocal waiting
        waiting += 1
        if waiting == 8:
            all_wait.set()
        await may_answer.wait()
        return answer_provider(request)

    async with mcp_client(provider=slow_provider) as client:
        async with asyncio.TaskGroup() as calls:
            running = [
                calls.create_task(client.call_tool("get_provider_status", {})) for _ in range(8)
            ]
            await all_wait.wait()
            message = await error_from(client, "get_provider_status", {})
            may_answer.set()
        later = await client.call_tool("get_provider_status", {})

    assert message == "Too many tool calls at once. Try again."
    assert not any(call.result().is_error for call in running)
    assert not later.is_error


def _crash(_request):
    message = "secret detail"
    raise RuntimeError(message)


async def test_an_unexpected_error_reveals_nothing():
    async with mcp_client(loki=_crash) as client:
        message = await error_from(client, "search_logs", LOGS)

    assert message == "Error executing tool search_logs"


async def test_logs_each_call(capsys):
    configure_logging(sys.stdout)
    search = {**LOGS, "text": "searched words"}

    async with mcp_client() as client:
        await client.call_tool("search_logs", search)
        await client.call_tool("search_logs", {**search, "service": "provider"})
        await client.call_tool("search_logs", {**search, "end": PERIOD["start"]})
        await client.call_tool("list_deploys", PERIOD)
    async with mcp_client(loki=_crash) as client:
        await client.call_tool("search_logs", search)

    output = capsys.readouterr().out
    entries = [json.loads(line) for line in output.splitlines()]
    calls = [entry for entry in entries if entry["event"] == "tool call finished"]
    assert [(call["tool"], call["outcome"]) for call in calls] == [
        ("search_logs", "answered"),
        ("search_logs", "refused"),
        ("search_logs", "refused"),
        ("list_deploys", "could_not_check"),
        ("search_logs", "unexpected_error"),
    ]
    assert all(call["duration_ms"] >= 0 for call in calls)
    for private in ("searched words", TOKEN, "a log line"):
        assert private not in output


async def test_logs_a_call_refused_for_load(capsys):
    configure_logging(sys.stdout)
    may_answer = asyncio.Event()

    async def slow_provider(request):
        await may_answer.wait()
        return answer_provider(request)

    async with mcp_client(provider=slow_provider) as client, asyncio.TaskGroup() as calls:
        tasks = [calls.create_task(client.call_tool("get_provider_status", {})) for _ in range(9)]
        # Eight wait for the source, so the first to finish is the one that was refused.
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        entry = json.loads(capsys.readouterr().out.splitlines()[-1])
        may_answer.set()

    assert (entry["tool"], entry["outcome"]) == ("get_provider_status", "busy")
