import asyncio
import time
from datetime import datetime
from uuid import uuid4

import httpx2
import pytest
from fastapi.testclient import TestClient

from payment_demo.outage import Outage
from payment_demo.provider import create_app


@pytest.fixture
def outage(tmp_path):
    return Outage(tmp_path / "started")


@pytest.fixture
def client(outage):
    with TestClient(create_app(outage, hold_seconds=0.2)) as client:
        yield client


def _charge(amount_cents=500):
    return {"order_id": str(uuid4()), "amount_cents": amount_cents}


def test_accepts_a_charge_when_healthy(client):
    response = client.post("/charges", json=_charge())

    assert response.status_code == 200
    assert response.json() == {"status": "accepted"}


def test_rejects_an_invalid_amount(client, invalid_amount):
    response = client.post("/charges", json=_charge(invalid_amount))

    assert response.status_code == 422


def test_health(client):
    assert client.get("/health").status_code == 200


def test_status_page_when_healthy(client):
    assert client.get("/status").json() == {
        "status": "operational",
        "message": "All systems are operational.",
        "since": None,
    }


def test_status_page_during_an_outage(client, outage):
    outage.start()

    page = client.get("/status").json()

    assert page["status"] == "major_outage"
    assert page["message"] == "Charge requests are not being processed."
    assert datetime.fromisoformat(page["since"]) == outage.started_at()


def test_charge_is_held_then_refused_during_an_outage(client, outage):
    outage.start()

    started = time.monotonic()
    response = client.post("/charges", json=_charge())

    assert time.monotonic() - started >= 0.2
    assert response.status_code == 503


@pytest.mark.anyio
async def test_status_page_answers_while_a_charge_is_held(outage):
    outage.start()
    transport = httpx2.ASGITransport(create_app(outage, hold_seconds=1))
    async with httpx2.AsyncClient(transport=transport, base_url="http://provider") as client:
        charge = asyncio.create_task(client.post("/charges", json=_charge()))
        await asyncio.sleep(0.1)

        started = time.monotonic()
        response = await client.get("/status")

        assert time.monotonic() - started < 0.5
        assert response.status_code == 200
        assert not charge.done()
        assert (await charge).status_code == 503
