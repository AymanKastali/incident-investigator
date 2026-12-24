import json
from uuid import uuid4

import httpx2
import pytest
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

from payment_demo.payments import create_app


class FakeProvider:
    """Answers every charge with a status code or an error, and keeps what it was sent."""

    def __init__(self):
        self.answer = 200
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return httpx2.Response(self.answer)


@pytest.fixture
def provider():
    return FakeProvider()


@pytest.fixture
def provider_client(provider):
    return httpx2.AsyncClient(transport=httpx2.MockTransport(provider), base_url="http://provider")


@pytest.fixture
def client(provider_client):
    with TestClient(create_app(provider_client)) as client:
        yield client


def _payment(amount_cents=500):
    return {"order_id": str(uuid4()), "amount_cents": amount_cents}


def _pay_and_read_single_log(client, payment):
    with capture_logs() as entries:
        response = client.post("/payments", json=payment)
    assert len(entries) == 1
    entry = entries[0]
    assert entry["order_id"] == payment["order_id"]
    assert entry["duration_ms"] >= 0
    return response, entry


def test_payment_succeeds_when_the_provider_accepts(client):
    response, entry = _pay_and_read_single_log(client, _payment())

    assert response.status_code == 200
    assert response.json() == {"status": "succeeded"}
    assert (entry["log_level"], entry["event"]) == ("info", "payment succeeded")


@pytest.mark.parametrize(
    ("error", "event"),
    [
        (httpx2.ReadTimeout("slow"), "provider did not respond"),
        (httpx2.ConnectError("refused"), "provider could not be reached"),
        (httpx2.DecodingError("corrupt"), "provider answer could not be read"),
    ],
)
def test_payment_fails_when_the_provider_does_not_answer(client, provider, error, event):
    provider.answer = error

    response, entry = _pay_and_read_single_log(client, _payment())

    assert response.status_code == 502
    assert response.json() == {"detail": "payment failed"}
    assert (entry["log_level"], entry["event"]) == ("error", event)


@pytest.mark.parametrize("status_code", [500, 404, 302])
def test_payment_fails_on_an_unexpected_answer(client, provider, status_code):
    provider.answer = status_code

    response, entry = _pay_and_read_single_log(client, _payment())

    assert response.status_code == 502
    assert response.json() == {"detail": "payment failed"}
    assert (entry["log_level"], entry["event"]) == ("error", "provider returned an error")
    assert entry["status_code"] == status_code


def test_sends_the_order_and_amount_to_the_provider(client, provider):
    payment = _payment(amount_cents=1234)

    client.post("/payments", json=payment)

    (request,) = provider.requests
    assert (request.method, request.url.path) == ("POST", "/charges")
    assert json.loads(request.content) == payment


def test_rejects_an_invalid_amount(client, provider, invalid_amount):
    response = client.post("/payments", json=_payment(invalid_amount))

    assert response.status_code == 422
    assert provider.requests == []
    metrics = client.get("/metrics").text
    assert 'payments_charge_duration_seconds_count{outcome="succeeded"} 0.0' in metrics
    assert 'payments_charge_duration_seconds_count{outcome="failed"} 0.0' in metrics


def test_counts_payments_by_outcome(client, provider):
    client.post("/payments", json=_payment())
    provider.answer = 500
    client.post("/payments", json=_payment())

    metrics = client.get("/metrics").text
    assert 'payments_charge_duration_seconds_count{outcome="succeeded"} 1.0' in metrics
    assert 'payments_charge_duration_seconds_count{outcome="failed"} 1.0' in metrics


def test_health_does_not_call_the_provider(client, provider):
    assert client.get("/health").status_code == 200
    assert provider.requests == []


def test_closes_the_provider_client_on_shutdown(provider_client):
    with TestClient(create_app(provider_client)):
        assert not provider_client.is_closed

    assert provider_client.is_closed
