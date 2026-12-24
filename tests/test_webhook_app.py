import asyncio
import json
import sys

import httpx2
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from incident_investigator.json_logging import configure_logging
from incident_investigator.webhook.alert_storage import AlertInvestigation, ReceivedAlert
from incident_investigator.webhook.app import create_app

pytestmark = pytest.mark.anyio

TOKEN = "correct-token"
AUTHORIZED = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def investigation_stored():
    return asyncio.Event()


def _client(sessions, investigation_stored, headers):
    app = create_app(sessions, TOKEN, investigation_stored)
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app), base_url="http://investigator:8000", headers=headers
    )


@pytest.fixture
async def http(sessions, investigation_stored):
    async with _client(sessions, investigation_stored, AUTHORIZED) as client:
        yield client


@pytest.fixture
async def http_without_token(sessions, investigation_stored):
    async with _client(sessions, investigation_stored, {}) as client:
        yield client


@pytest.fixture
async def http_without_database(investigation_stored):
    engine = create_async_engine("postgresql+psycopg://investigator@127.0.0.1:1/investigator")
    async with _client(async_sessionmaker(engine), investigation_stored, AUTHORIZED) as client:
        yield client
    await engine.dispose()


async def test_stores_a_notification(http, investigation_stored, notification, read_all):
    response = await http.post("/alerts", json=notification)

    assert response.status_code == 202
    (investigation,) = await read_all(AlertInvestigation)
    assert investigation.status == "waiting"
    received = {alert.name: alert for alert in await read_all(ReceivedAlert)}
    assert set(received) == {"OrdersFailing", "ServiceDown"}
    assert {alert.investigation_id for alert in received.values()} == {investigation.id}
    orders_failing = received["OrdersFailing"]
    assert orders_failing.fingerprint == "5ef77f1f8a3ecb8d"
    assert orders_failing.service == "checkout"
    assert orders_failing.summary == "100% of orders are failing."
    assert orders_failing.starts_at.isoformat() == "2026-12-24T06:15:21.099123+00:00"
    assert investigation_stored.is_set()


async def test_a_repeated_notification_starts_nothing(
    http, investigation_stored, notification, read_all
):
    await http.post("/alerts", json=notification)
    investigation_stored.clear()

    response = await http.post("/alerts", json=notification)

    assert response.status_code == 202
    assert len(await read_all(AlertInvestigation)) == 1
    assert not investigation_stored.is_set()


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
async def test_refuses_a_missing_or_wrong_token(
    http_without_token, notification, read_all, headers
):
    response = await http_without_token.post("/alerts", headers=headers, json=notification)

    assert response.status_code == 401
    assert await read_all(AlertInvestigation) == []


async def test_refuses_a_body_that_is_not_json(http, read_all):
    response = await http.post(
        "/alerts", content=b"no JSON", headers={"Content-Type": "application/json"}
    )

    assert response.status_code == 422
    assert await read_all(AlertInvestigation) == []


async def test_refuses_a_notification_without_alerts(http, notification, read_all):
    response = await http.post("/alerts", json={**notification, "alerts": []})

    assert response.status_code == 422
    assert await read_all(AlertInvestigation) == []


MISSING = object()


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("fingerprint",), MISSING),
        (("fingerprint",), "5ef77f1f8a3ecb8"),
        (("fingerprint",), "5ef77f1f8a3ecb8g"),
        (("startsAt",), MISSING),
        (("startsAt",), "2026-12-24T06:15:21"),
        (("startsAt",), "yesterday"),
        (("labels", "alertname"), MISSING),
        (("labels", "alertname"), ""),
        (("labels", "service"), MISSING),
        (("labels", "service"), ""),
        (("annotations", "summary"), MISSING),
        (("annotations", "summary"), ""),
    ],
)
async def test_refuses_an_invalid_notification(http, notification, read_all, path, value):
    *parents, field = path
    # The second alert, so that a valid one before it must not be stored either.
    holder = notification["alerts"][1]
    for parent in parents:
        holder = holder[parent]
    if value is MISSING:
        del holder[field]
    else:
        holder[field] = value

    response = await http.post("/alerts", json=notification)

    assert response.status_code == 422
    assert await read_all(AlertInvestigation) == []


@pytest.mark.parametrize("starts_at", ["9999-12-31T23:59:59-10:00", "0001-01-01T00:00:00+10:00"])
async def test_a_time_that_cannot_be_read_back_is_refused(http, notification, read_all, starts_at):
    notification["alerts"][0]["startsAt"] = starts_at

    response = await http.post("/alerts", json=notification)

    assert response.status_code == 422
    assert await read_all(AlertInvestigation) == []


async def test_an_ended_alert_is_stored(http, notification, read_all):
    notification["alerts"][0]["status"] = "resolved"

    response = await http.post("/alerts", json=notification)

    assert response.status_code == 202
    assert len(await read_all(ReceivedAlert)) == 2


async def test_a_database_that_is_down_asks_for_a_retry(
    http_without_database, investigation_stored, notification, capsys
):
    configure_logging(sys.stdout)

    response = await http_without_database.post("/alerts", json=notification)

    assert response.status_code == 503
    assert not investigation_stored.is_set()
    output = capsys.readouterr().out
    assert "OperationalError" in output
    assert "127.0.0.1" not in output
    assert TOKEN not in output


async def test_health_needs_no_token_and_no_database(http_without_database):
    del http_without_database.headers["Authorization"]

    assert (await http_without_database.get("/health")).status_code == 200


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
async def test_has_no_documentation_pages(http, path):
    assert (await http.get(path)).status_code == 404


async def test_logs_one_line_without_the_alert(http, notification, read_all, capsys):
    configure_logging(sys.stdout)

    await http.post("/alerts", json=notification)

    output = capsys.readouterr().out
    (entry,) = [json.loads(line) for line in output.splitlines()]
    (investigation,) = await read_all(AlertInvestigation)
    assert entry["event"] == "alerts received"
    assert entry["investigation_id"] == str(investigation.id)
    assert entry["new_alerts"] == 2
    for private in ("OrdersFailing", "checkout", "orders are failing", TOKEN):
        assert private not in output
