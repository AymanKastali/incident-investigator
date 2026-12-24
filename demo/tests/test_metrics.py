import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.routing import Route

from payment_demo.metrics import RequestDurations


def _durations():
    return RequestDurations("x", "A test metric.", success="paid", failure="failed")


def _served_metrics(durations):
    app = FastAPI()
    app.router.routes.append(Route("/metrics", durations.endpoint()))
    return TestClient(app).get("/metrics").text.splitlines()


def test_both_outcomes_start_at_zero():
    metrics = _served_metrics(_durations())

    assert 'x_count{outcome="paid"} 0.0' in metrics
    assert 'x_count{outcome="failed"} 0.0' in metrics


def test_a_block_that_completes_is_a_success():
    durations = _durations()

    with durations.measure():
        pass

    metrics = _served_metrics(durations)
    assert 'x_count{outcome="paid"} 1.0' in metrics
    assert 'x_count{outcome="failed"} 0.0' in metrics


@pytest.mark.parametrize("error", [HTTPException(503), RuntimeError("unexpected")])
def test_a_block_that_raises_is_a_failure(error):
    durations = _durations()

    with pytest.raises(type(error)) as raised, durations.measure():
        raise error

    assert raised.value is error
    metrics = _served_metrics(durations)
    assert 'x_count{outcome="paid"} 0.0' in metrics
    assert 'x_count{outcome="failed"} 1.0' in metrics


def test_instances_do_not_share_counts():
    measured, untouched = _durations(), _durations()

    with measured.measure():
        pass

    assert 'x_count{outcome="paid"} 1.0' in _served_metrics(measured)
    assert 'x_count{outcome="paid"} 0.0' in _served_metrics(untouched)
