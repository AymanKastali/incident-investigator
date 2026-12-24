from datetime import UTC, datetime, timedelta

import httpx2
import pytest

from incident_investigator.source_tools import Service
from incident_investigator.source_tools.failures import CouldNotCheckError
from incident_investigator.source_tools.metrics import get_request_metrics
from incident_investigator.source_tools.period import Period

pytestmark = pytest.mark.anyio

END = datetime(2026, 12, 24, 12, 0, 0, 99_500, tzinfo=UTC)
TEN_MINUTES = Period(END - timedelta(minutes=10), END)


class FakePrometheus:
    """Answers each query with the same value at every step, or with nothing for None."""

    def __init__(self, success="paid"):
        self.success = success
        self.requests_per_second = {success: 1.9, "failed": 0.1}
        self.average_seconds = {success: 0.021, "failed": 2.003}
        self.up = 1
        self.steps_without_up = set()
        self.queries = []

    def __call__(self, request):
        params = request.url.params
        self.queries.append(params["query"])
        first = datetime.fromisoformat(params["start"]).timestamp()
        last = datetime.fromisoformat(params["end"]).timestamp()
        step = int(params["step"].removesuffix("ms")) / 1000
        moments = [first + number * step for number in range(round((last - first) / step) + 1)]
        result = [
            {
                "metric": labels,
                "values": [
                    [round(moment, 3), str(value)]
                    for number, moment in enumerate(moments, start=1)
                    if "up{" not in params["query"] or number not in self.steps_without_up
                ],
            }
            for labels, value in self._series(params["query"])
            if value is not None
        ]
        body = {"status": "success", "data": {"resultType": "matrix", "result": result}}
        return httpx2.Response(200, json=body)

    def _series(self, query):
        if "up{" in query:
            return [({"job": "checkout"}, self.up)]
        rates = self.requests_per_second
        if "_sum" in query:
            rates = {
                outcome: rate and rate * self.average_seconds[outcome]
                for outcome, rate in rates.items()
            }
        return [({"outcome": outcome}, rate) for outcome, rate in rates.items()]


async def _ask(handler, period=TEN_MINUTES, service=Service.CHECKOUT):
    transport = httpx2.MockTransport(handler)
    async with httpx2.AsyncClient(transport=transport, base_url="http://prometheus") as prometheus:
        return await get_request_metrics(prometheus, service, period)


async def _ask_for_lines(handler, period=TEN_MINUTES, service=Service.CHECKOUT):
    answer = await _ask(handler, period, service)
    return answer.text.splitlines()


async def test_reports_each_step():
    first_line, *steps = await _ask_for_lines(FakePrometheus())

    assert first_line == (
        "Requests of checkout from 2026-12-24T11:50:00.099Z to 2026-12-24T12:00:00.099Z,"
        " in 10 steps of 60 seconds"
    )
    assert len(steps) == 10
    assert steps[0] == (
        "2026-12-24T11:50:00.099Z to 2026-12-24T11:51:00.099Z: 2.0 requests/s, 5.0% failed,"
        " average 21 ms when paid, 2003 ms when failed; service readable"
    )
    assert steps[-1].startswith("2026-12-24T11:59:00.099Z to 2026-12-24T12:00:00.099Z: 2.0")


async def test_payments_uses_its_own_metric_and_outcome():
    prometheus = FakePrometheus(success="succeeded")

    _, step, *_ = await _ask_for_lines(prometheus, service=Service.PAYMENTS)

    assert "when succeeded" in step
    assert any("payments_charge_duration_seconds_count" in query for query in prometheus.queries)
    assert not any("checkout" in query for query in prometheus.queries)


@pytest.mark.parametrize(
    ("seconds", "covered", "step_count"),
    [
        (
            100,
            "2026-12-24T11:58:20.100Z to 2026-12-24T12:00:00.099Z, in 3 steps of 33.333 seconds",
            3,
        ),
        (
            10,
            "2026-12-24T11:59:30.099Z to 2026-12-24T12:00:00.099Z, in 1 step of 30 seconds",
            1,
        ),
    ],
)
async def test_a_short_period_has_fewer_steps(seconds, covered, step_count):
    period = Period(END - timedelta(seconds=seconds), END)

    described_period, *steps = await _ask_for_lines(FakePrometheus(), period)

    assert described_period == f"Requests of checkout from {covered}"
    assert len(steps) == step_count


@pytest.mark.parametrize("missing", [{"paid": None, "failed": None}, {"paid": 1, "failed": None}])
async def test_missing_measurements_are_no_data(missing):
    prometheus = FakePrometheus()
    prometheus.requests_per_second = missing

    _, step, *_ = await _ask_for_lines(prometheus)

    assert step.endswith("Z: no data; service readable")


async def test_no_requests_is_not_zero_percent_failed():
    prometheus = FakePrometheus()
    prometheus.requests_per_second = {"paid": 0, "failed": 0}

    _, step, *_ = await _ask_for_lines(prometheus)

    assert step.endswith("Z: no requests; service readable")


@pytest.mark.parametrize(
    ("paid", "failed", "wording"),
    [
        (4999, 1, " less than 0.1% failed,"),
        (1, 4999, " more than 99.9% failed,"),
        (1, 0, " 0% failed, average 21 ms when paid;"),
        (0, 1, " 100% failed, average 2003 ms when failed;"),
    ],
)
async def test_a_small_share_is_not_rounded_to_none_or_all(paid, failed, wording):
    prometheus = FakePrometheus()
    prometheus.requests_per_second = {"paid": paid, "failed": failed}

    _, step, *_ = await _ask_for_lines(prometheus)

    assert wording in step


async def test_a_few_requests_are_not_rounded_to_none():
    prometheus = FakePrometheus()
    prometheus.requests_per_second = {"paid": 0.017, "failed": 0}

    _, step, *_ = await _ask_for_lines(prometheus)

    assert "Z: less than 0.1 requests/s, 0% failed" in step


@pytest.mark.parametrize(
    ("up", "wording"),
    [
        (1, "service readable"),
        (0, "service not readable"),
        (0.5, "service readable 50% of the time"),
        (0.999, "service readable 99% of the time"),
        (None, "no data on whether the service was readable"),
    ],
)
async def test_says_whether_prometheus_could_read_the_service(up, wording):
    prometheus = FakePrometheus()
    prometheus.up = up

    _, step, *_ = await _ask_for_lines(prometheus)

    assert step.endswith(f"; {wording}")


def _raise(error):
    raise error


@pytest.mark.parametrize(
    ("handler", "reason"),
    [
        (lambda _: _raise(httpx2.ReadTimeout("slow")), "no answer within 5 seconds"),
        (lambda _: _raise(httpx2.ConnectError("refused")), "it could not be reached"),
        (lambda _: httpx2.Response(503), "it answered with status 503"),
        (lambda _: httpx2.Response(200, text="<html>"), "its answer could not be read"),
    ],
)
async def test_a_failing_prometheus_is_a_failed_check(handler, reason):
    with pytest.raises(CouldNotCheckError) as caught:
        await _ask(handler)

    assert str(caught.value) == f"Could not check the metrics: {reason}"


@pytest.mark.parametrize(
    ("rates", "up"),
    [
        ({"paid": None, "failed": None}, 1),
        ({"paid": 1, "failed": None}, 1),
        ({"paid": None, "failed": 1}, 1),
        ({"paid": 1, "failed": 0}, 0),
        ({"paid": 1, "failed": 0}, 0.5),
        ({"paid": 1, "failed": 0}, 0.999),
        ({"paid": 1, "failed": 0}, None),
    ],
)
async def test_incomplete_metrics_are_missing_data(rates, up):
    prometheus = FakePrometheus()
    prometheus.requests_per_second = rates
    prometheus.up = up

    answer = await _ask(prometheus)

    (missing,) = answer.missing_data
    assert missing == (
        "The metrics of checkout are incomplete in 10 of 10 steps,"
        " from 2026-12-24T11:50:00.099Z to 2026-12-24T12:00:00.099Z."
    )


async def test_missing_data_names_only_the_affected_stretch():
    prometheus = FakePrometheus()
    prometheus.steps_without_up = {3, 5}

    answer = await _ask(prometheus)

    (missing,) = answer.missing_data
    assert missing == (
        "The metrics of checkout are incomplete in 2 of 10 steps,"
        " from 2026-12-24T11:52:00.099Z to 2026-12-24T11:55:00.099Z."
    )


async def test_no_requests_is_not_missing_data():
    prometheus = FakePrometheus()
    prometheus.requests_per_second = {"paid": 0, "failed": 0}

    answer = await _ask(prometheus)

    assert answer.missing_data == ()
