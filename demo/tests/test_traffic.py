import asyncio
import json

import httpx2
import pytest
from structlog.testing import capture_logs

from payment_demo.traffic import send_orders

pytestmark = pytest.mark.anyio


@pytest.fixture
def heartbeat_file(tmp_path):
    return tmp_path / "last-order"


async def _send_orders_for(seconds, handler, heartbeat_file):
    transport = httpx2.MockTransport(handler)
    async with httpx2.AsyncClient(transport=transport, base_url="http://checkout") as checkout:
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(seconds):
                await send_orders(checkout, heartbeat_file, interval_seconds=0.05)


async def test_keeps_its_rate_when_checkout_is_slow(heartbeat_file):
    started = []

    async def never_answer(request):
        started.append(request)
        await asyncio.Event().wait()

    await _send_orders_for(0.5, never_answer, heartbeat_file)

    assert 7 <= len(started) <= 11


async def _assert_carries_on(handler, heartbeat_file):
    sent = []

    def record_and_answer(request):
        sent.append(request)
        return handler(request)

    with capture_logs() as entries:
        await _send_orders_for(0.3, record_and_answer, heartbeat_file)

    assert len(sent) > 1
    assert len(entries) == len(sent)
    assert {(entry["log_level"], entry["event"]) for entry in entries} == {
        ("error", "order was not placed")
    }


async def test_carries_on_when_checkout_is_down(heartbeat_file):
    def refuse_connection(_request):
        message = "refused"
        raise httpx2.ConnectError(message)

    await _assert_carries_on(refuse_connection, heartbeat_file)


async def test_carries_on_when_an_order_fails(heartbeat_file):
    await _assert_carries_on(lambda _request: httpx2.Response(503), heartbeat_file)


async def test_sends_valid_amounts(heartbeat_file):
    requests = []

    def accept(request):
        requests.append(request)
        return httpx2.Response(201)

    with capture_logs() as entries:
        await _send_orders_for(0.3, accept, heartbeat_file)

    assert len(requests) > 1
    assert {(request.method, request.url.path) for request in requests} == {("POST", "/orders")}
    amounts = [json.loads(request.content)["amount_cents"] for request in requests]
    assert all(type(amount) is int and 1 <= amount <= 1_000_000 for amount in amounts)
    assert entries == []


async def test_updates_the_heartbeat_file(heartbeat_file):
    await _send_orders_for(0.1, lambda _request: httpx2.Response(201), heartbeat_file)

    assert heartbeat_file.exists()
