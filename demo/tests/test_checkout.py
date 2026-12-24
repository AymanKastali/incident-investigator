import json
import time

import httpx2
import psycopg
import pytest
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

from payment_demo.checkout import create_app

UNREACHABLE_DATABASE = "host=127.0.0.1 port=1 dbname=demo user=demo"


class FakePayments:
    """Answers every payment with a status code or an error, and keeps what it was sent."""

    def __init__(self):
        self.answer = 200
        self.requests = []

    def __call__(self, request):
        self.requests.append(json.loads(request.content))
        if isinstance(self.answer, Exception):
            raise self.answer
        return httpx2.Response(self.answer)


def _payments_client(handler):
    return httpx2.AsyncClient(transport=httpx2.MockTransport(handler), base_url="http://payments")


@pytest.fixture
def payments():
    return FakePayments()


@pytest.fixture
def client(conninfo, payments):
    with TestClient(create_app(conninfo, _payments_client(payments))) as client:
        yield client


def _order_and_read_single_log(client):
    with capture_logs() as entries:
        response = client.post("/orders", json={"amount_cents": 500})
    assert len(entries) == 1
    assert entries[0]["duration_ms"] >= 0
    return response, entries[0]


def _stored_orders(database):
    return [
        (str(order_id), amount_cents, status)
        for order_id, amount_cents, status in database.execute(
            "SELECT id, amount_cents, status FROM orders"
        )
    ]


def test_paid_order(client, database, payments):
    response, entry = _order_and_read_single_log(client)

    assert response.status_code == 201
    order_id = response.json()["order_id"]
    assert response.json() == {"order_id": order_id, "status": "paid"}
    assert _stored_orders(database) == [(order_id, 500, "paid")]
    assert payments.requests == [{"order_id": order_id, "amount_cents": 500}]
    assert (entry["log_level"], entry["event"]) == ("info", "order paid")
    assert entry["order_id"] == order_id


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (502, "HTTPStatusError"),
        (httpx2.ReadTimeout("slow"), "ReadTimeout"),
        (httpx2.ConnectError("refused"), "ConnectError"),
    ],
)
def test_order_fails_when_payments_fails(client, database, payments, answer, error):
    payments.answer = answer

    response, entry = _order_and_read_single_log(client)

    assert response.status_code == 503
    assert response.json() == {"detail": "payment failed"}
    assert _stored_orders(database) == [(entry["order_id"], 500, "failed")]
    assert (entry["log_level"], entry["event"]) == ("error", "order failed")
    assert entry["error"] == error


@pytest.mark.usefixtures("database")
def test_order_is_pending_while_payment_is_in_progress(conninfo):
    statuses_during_payment = []

    def read_status(_request):
        with psycopg.connect(conninfo) as connection:
            statuses_during_payment.extend(connection.execute("SELECT status FROM orders"))
        return httpx2.Response(200)

    with TestClient(create_app(conninfo, _payments_client(read_status))) as client:
        client.post("/orders", json={"amount_cents": 500})

    assert statuses_during_payment == [("pending",)]


def test_rejects_an_invalid_amount(client, database, payments, invalid_amount):
    response = client.post("/orders", json={"amount_cents": invalid_amount})

    assert response.status_code == 422
    assert _stored_orders(database) == []
    assert payments.requests == []
    metrics = client.get("/metrics").text
    assert 'checkout_order_duration_seconds_count{outcome="paid"} 0.0' in metrics
    assert 'checkout_order_duration_seconds_count{outcome="failed"} 0.0' in metrics


@pytest.mark.usefixtures("database")
def test_counts_orders_by_outcome(client, payments):
    client.post("/orders", json={"amount_cents": 500})
    payments.answer = 502
    client.post("/orders", json={"amount_cents": 500})

    metrics = client.get("/metrics").text
    assert 'checkout_order_duration_seconds_count{outcome="paid"} 1.0' in metrics
    assert 'checkout_order_duration_seconds_count{outcome="failed"} 1.0' in metrics


def test_counts_an_order_as_failed_when_the_database_is_down(payments):
    app = create_app(UNREACHABLE_DATABASE, _payments_client(payments))
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/orders", json={"amount_cents": 500})

        assert response.status_code == 500
        metrics = client.get("/metrics").text
        assert 'checkout_order_duration_seconds_count{outcome="paid"} 0.0' in metrics
        assert 'checkout_order_duration_seconds_count{outcome="failed"} 1.0' in metrics


def test_health_when_the_database_answers(client, payments):
    assert client.get("/health").status_code == 200
    assert payments.requests == []


def test_health_when_the_database_is_down(payments):
    with TestClient(create_app(UNREACHABLE_DATABASE, _payments_client(payments))) as client:
        started = time.monotonic()
        response = client.get("/health")

        assert time.monotonic() - started < 3
        assert response.status_code == 503


def test_closes_the_payments_client_on_shutdown(conninfo, payments):
    payments_client = _payments_client(payments)

    with TestClient(create_app(conninfo, payments_client)):
        assert not payments_client.is_closed

    assert payments_client.is_closed
