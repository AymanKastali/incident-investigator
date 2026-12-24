"""Reads the services' request metrics from Prometheus."""

from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

from pydantic import BaseModel

from incident_investigator.source_tools import Service
from incident_investigator.source_tools.failures import checking
from incident_investigator.source_tools.period import EPOCH, Period, format_time
from incident_investigator.source_tools.query_api import Answer, fetch_results
from incident_investigator.source_tools.tool_answer import ToolAnswer

if TYPE_CHECKING:
    from datetime import datetime

    import httpx2

_MAX_STEPS = 10
# Several times the interval at which Prometheus reads the services, or a rate has no data.
_SHORTEST_STEP = timedelta(seconds=30)
_MILLISECOND = timedelta(milliseconds=1)

_FAILED = "failed"


@dataclass(frozen=True)
class _DurationMetric:
    """The histogram in which a service measures its requests, by outcome."""

    name: str
    success: str


_DURATION_METRICS = {
    Service.CHECKOUT: _DurationMetric("checkout_order_duration_seconds", success="paid"),
    Service.PAYMENTS: _DurationMetric("payments_charge_duration_seconds", success="succeeded"),
}


async def get_request_metrics(
    prometheus: httpx2.AsyncClient, service: Service, period: Period
) -> ToolAnswer:
    """Describe the requests of a service in up to 10 equal steps."""
    steps = _Steps.covering(period)
    metric = _DURATION_METRICS[service]
    async with checking("the metrics"):
        request_rates = await _query_by_outcome(prometheus, steps, f"{metric.name}_count")
        duration_rates = await _query_by_outcome(prometheus, steps, f"{metric.name}_sum")
        readable_shares = await _query_readable_shares(prometheus, steps, service)

    lines = [f"Requests of {service} from {_describe_steps(steps)}"]
    incomplete_steps: list[Period] = []
    for step in steps.periods():
        requests = _RequestsInStep(
            success=metric.success,
            rates=_values_at(step.end, request_rates),
            duration_rates=_values_at(step.end, duration_rates),
        )
        readable_share = readable_shares.get(_to_milliseconds(step.end))
        lines.append(f"{step}: {requests.describe()}; {_describe_readable(readable_share)}")
        was_always_readable = readable_share == 1
        is_complete = requests.were_measured and was_always_readable
        if not is_complete:
            incomplete_steps.append(step)
    return ToolAnswer("\n".join(lines), _describe_missing_data(service, steps, incomplete_steps))


def _describe_missing_data(
    service: Service, steps: _Steps, incomplete_steps: list[Period]
) -> tuple[str, ...]:
    if not incomplete_steps:
        return ()
    affected_period = Period(incomplete_steps[0].start, incomplete_steps[-1].end)
    affected_steps = f"{len(incomplete_steps)} of {steps.count} {_step_word(steps.count)}"
    return (
        f"The metrics of {service} are incomplete in {affected_steps}, from {affected_period}.",
    )


@dataclass(frozen=True)
class _Steps:
    """Equal steps, the last of which ends with the period."""

    count: int
    length: timedelta
    end: datetime

    @classmethod
    def covering(cls, period: Period) -> _Steps:
        """Split the period. One shorter than a single step is extended into the past."""
        period_length = period.end - period.start
        count = max(1, min(_MAX_STEPS, period_length // _SHORTEST_STEP))
        length = max(_SHORTEST_STEP, period_length / count)
        # Prometheus works in whole milliseconds.
        return cls(count, _in_whole_milliseconds(length), period.end)

    def periods(self) -> list[Period]:
        ends = [self.end - self.length * later for later in reversed(range(self.count))]
        return [Period(end - self.length, end) for end in ends]

    def whole_period(self) -> Period:
        return Period(self.end - self.length * self.count, self.end)

    def duration(self) -> str:
        """Return the length of a step in the notation of Prometheus."""
        return f"{self.length // _MILLISECOND}ms"


@dataclass(frozen=True)
class _RequestsInStep:
    """What was measured in one step, per second and by outcome."""

    success: str
    rates: dict[str, float]
    duration_rates: dict[str, float]

    @property
    def were_measured(self) -> bool:
        return self.success in self.rates and _FAILED in self.rates

    def describe(self) -> str:
        if not self.were_measured:
            return "no data"
        failure_rate = self.rates[_FAILED]
        total_rate = self.rates[self.success] + failure_rate
        if total_rate == 0:
            return "no requests"
        figures = [
            f"{_describe_rate(total_rate)} requests/s",
            f"{_describe_share(failure_rate / total_rate)} failed",
        ]
        averages = self._describe_averages()
        if averages:
            figures.append(f"average {', '.join(averages)}")
        return ", ".join(figures)

    def _describe_averages(self) -> list[str]:
        averages = []
        for outcome in (self.success, _FAILED):
            request_rate = self.rates[outcome]
            duration_rate = self.duration_rates.get(outcome)
            if request_rate == 0 or duration_rate is None:
                continue
            average_milliseconds = duration_rate / request_rate * 1000
            averages.append(f"{average_milliseconds:.0f} ms when {outcome}")
        return averages


def _describe_steps(steps: _Steps) -> str:
    step_word = _step_word(steps.count)
    step_seconds = steps.length.total_seconds()
    return f"{steps.whole_period()}, in {steps.count} {step_word} of {step_seconds:g} seconds"


def _step_word(count: int) -> str:
    return "step" if count == 1 else "steps"


def _describe_rate(rate: float) -> str:
    smallest_shown = 0.1
    return f"less than {smallest_shown}" if rate < smallest_shown else f"{rate:.1f}"


def _describe_share(share: float) -> str:
    """Return a percentage that says none or all only when that is exactly so."""
    smallest_shown, largest_shown = 0.001, 0.999
    if share in (0, 1):
        return f"{share:.0%}"
    if share < smallest_shown:
        return f"less than {smallest_shown:.1%}"
    if share > largest_shown:
        return f"more than {largest_shown:.1%}"
    return f"{share:.1%}"


def _describe_readable(share: float | None) -> str:
    if share is None:
        return "no data on whether the service was readable"
    if share == 0:
        return "service not readable"
    if share == 1:
        return "service readable"
    # Never shown as 0% or 100%, because it was neither.
    percentage = min(99, max(1, round(share * 100)))
    return f"service readable {percentage}% of the time"


# The values of one series, by the time in milliseconds at which their step ends.
type _ValuesByTime = dict[int, float]


async def _query_by_outcome(
    prometheus: httpx2.AsyncClient, steps: _Steps, counter: str
) -> dict[str, _ValuesByTime]:
    """Return how much the counter grew per second."""
    query = f"sum by (outcome) (rate({counter}[{steps.duration()}]))"
    series_by_outcome = await _query_steps(prometheus, steps, query)
    return {series.metric.outcome: series.values_by_time() for series in series_by_outcome}


async def _query_readable_shares(
    prometheus: httpx2.AsyncClient, steps: _Steps, service: Service
) -> _ValuesByTime:
    """Return for how much of each step Prometheus could read the service, from 0 to 1."""
    query = f'avg_over_time(up{{job="{service}"}}[{steps.duration()}])'
    matching_series = await _query_steps(prometheus, steps, query)
    if not matching_series:
        return {}
    return matching_series[0].values_by_time()


async def _query_steps(prometheus: httpx2.AsyncClient, steps: _Steps, query: str) -> list[_Series]:
    first_step, *_ = steps.periods()
    return await fetch_results(
        prometheus,
        "/api/v1/query_range",
        {
            "query": query,
            "start": format_time(first_step.end),
            "end": format_time(steps.end),
            "step": steps.duration(),
        },
        Answer[_Series],
    )


def _values_at(moment: datetime, series: dict[str, _ValuesByTime]) -> dict[str, float]:
    time = _to_milliseconds(moment)
    return {outcome: values[time] for outcome, values in series.items() if time in values}


def _to_milliseconds(moment: datetime) -> int:
    return (moment - EPOCH) // _MILLISECOND


def _in_whole_milliseconds(length: timedelta) -> timedelta:
    return length // _MILLISECOND * _MILLISECOND


class _Labels(BaseModel):
    outcome: str = ""


class _Series(BaseModel):
    metric: _Labels
    values: list[tuple[float, float]]

    def values_by_time(self) -> _ValuesByTime:
        return {round(seconds * 1000): value for seconds, value in self.values}
