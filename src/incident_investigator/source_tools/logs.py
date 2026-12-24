"""Reads the services' logs from Loki."""

import json
import math
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel

from incident_investigator.source_tools.failures import checking
from incident_investigator.source_tools.outside_text import clean_outside_text
from incident_investigator.source_tools.period import Period, format_time

if TYPE_CHECKING:
    import httpx2

    from incident_investigator.source_tools import Service

_MAX_LINES = 10
_MAX_EVENTS = 20

_SOURCE = "the logs"
_NO_EVENT_NAME = "(no event name, for example a line that is not JSON)"
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class LogLevel(StrEnum):
    """The levels as Loki detects them. It turns "warning" into "warn"."""

    INFO = "info"
    WARN = "warn"
    ERROR = "error"
    CRITICAL = "critical"
    UNKNOWN = "unknown"


async def count_log_events(loki: httpx2.AsyncClient, service: Service, period: Period) -> str:
    """Describe the different log events of a service, most frequent first."""
    logs = _ServiceLogs(loki, service, period)
    async with checking(_SOURCE):
        collected = await logs.summarize_collected()
        event_counts = await logs.count_events()
    return "\n".join(
        [
            f"Log events of {service} from {period}",
            _describe_collected(service, collected),
            *_describe_events(event_counts),
        ]
    )


async def search_logs(
    loki: httpx2.AsyncClient,
    service: Service,
    period: Period,
    level: LogLevel | None,
    text: str | None,
) -> str:
    """Describe the lines that match, oldest first. The search text is not in the result."""
    level_wording = "" if level is None else f", level {level},"
    first_line = f"Log lines of {service}{level_wording} from {period}"
    logs = _ServiceLogs(loki, service, period)
    async with checking(_SOURCE):
        collected = await logs.summarize_collected()
        if collected is None:
            return f"{first_line}\n{_describe_collected(service, collected)}"
        filters = _line_filters(level, text)
        matching_count = await logs.count_lines(filters)
        oldest_lines = await logs.read_lines(filters, "forward", _MAX_LINES)
        unknown_level_count = await _count_left_out_unknown_level(logs, level, text)
    return "\n".join(
        [
            first_line,
            _describe_collected(service, collected),
            _describe_match_count(matching_count),
            *_describe_unknown_level(unknown_level_count),
            *(_describe_line(line) for line in oldest_lines),
        ]
    )


async def _count_left_out_unknown_level(
    logs: _ServiceLogs, level: LogLevel | None, text: str | None
) -> int:
    """Count the lines that only the level kept out of a search, because Loki found no level."""
    if level is None or level is LogLevel.UNKNOWN:
        return 0
    return await logs.count_lines(_line_filters(LogLevel.UNKNOWN, text))


def _line_filters(level: LogLevel | None, text: str | None) -> str:
    level_filter = "" if level is None else f' | detected_level="{level}"'
    # JSON escapes quotes and backslashes the way Loki's query language expects, but not the
    # surrogate pairs it would write for an emoji.
    text_filter = "" if text is None else f" |= {json.dumps(text, ensure_ascii=False)}"
    return level_filter + text_filter


@dataclass(frozen=True)
class _LogLine:
    logged_at: datetime
    level: str
    text: str


@dataclass(frozen=True)
class _CollectedLines:
    count: int
    first_at: datetime
    last_at: datetime


@dataclass(frozen=True)
class _Event:
    level: str
    name: str | None


@dataclass(frozen=True)
class _ServiceLogs:
    """The logs of one service in one period."""

    loki: httpx2.AsyncClient
    service: Service
    period: Period

    async def summarize_collected(self) -> _CollectedLines | None:
        """Return None if nothing was collected."""
        first_lines = await self.read_lines("", "forward", 1)
        last_lines = await self.read_lines("", "backward", 1)
        if not first_lines or not last_lines:
            return None
        return _CollectedLines(
            await self.count_lines(""), first_lines[0].logged_at, last_lines[0].logged_at
        )

    async def count_lines(self, filters: str) -> int:
        counts = await self._query_counts(
            f"sum(count_over_time({self._selector}{filters} {self._range}))"
        )
        return sum(sample.count for sample in counts)

    async def count_events(self) -> Counter[_Event]:
        """Count the lines of each event. A line without an event name is counted too."""
        # A line that is not JSON sets the error label, and Loki refuses to count such lines.
        counts = await self._query_counts(
            f"sum by (event, detected_level) (count_over_time({self._selector}"
            f' | json event="event" | drop __error__, __error_details__ {self._range}))'
        )
        lines_by_event: Counter[_Event] = Counter()
        for sample in counts:
            event = _Event(sample.metric.detected_level, sample.metric.event or None)
            lines_by_event[event] += sample.count
        return lines_by_event

    async def read_lines(
        self, filters: str, direction: Literal["forward", "backward"], limit: int
    ) -> list[_LogLine]:
        """Read lines in time order: the oldest ones going forward, the newest going backward."""
        response = await self.loki.get(
            "/loki/api/v1/query_range",
            params={
                "query": self._selector + filters,
                # One nanosecond later than the period, because here Loki includes the start and
                # not the end. In a count it does the opposite.
                "start": _to_nanoseconds(self.period.start) + 1,
                "end": _to_nanoseconds(self.period.end) + 1,
                "direction": direction,
                "limit": limit,
            },
        )
        response.raise_for_status()
        answer = _LinesAnswer.model_validate_json(response.content)
        lines = [
            _LogLine(_from_nanoseconds(logged_at), stream.stream.detected_level, text)
            for stream in answer.data.result
            for logged_at, text in stream.values
        ]
        return sorted(lines, key=lambda line: line.logged_at)

    async def _query_counts(self, query: str) -> list[_CountSample]:
        response = await self.loki.get(
            "/loki/api/v1/query",
            params={"query": query, "time": _to_nanoseconds(self.period.end)},
        )
        response.raise_for_status()
        return _CountsAnswer.model_validate_json(response.content).data.result

    @property
    def _selector(self) -> str:
        return f'{{service="{self.service}"}}'

    @property
    def _range(self) -> str:
        period_length = self.period.end - self.period.start
        milliseconds = math.ceil(period_length / timedelta(milliseconds=1))
        return f"[{milliseconds}ms]"


def _to_nanoseconds(moment: datetime) -> int:
    # In whole numbers, because a float cannot hold today's date in nanoseconds.
    microseconds = (moment - _EPOCH) // timedelta(microseconds=1)
    return microseconds * 1000


def _from_nanoseconds(nanoseconds: int) -> datetime:
    return _EPOCH + timedelta(microseconds=nanoseconds // 1000)


def _describe_collected(service: Service, collected: _CollectedLines | None) -> str:
    if collected is None:
        return f"{service} logged nothing in this period, or its logs were not collected."
    return (
        f"{_line_count(collected.count)} collected from the service,"
        f" the first at {format_time(collected.first_at)},"
        f" the last at {format_time(collected.last_at)}"
    )


def _describe_events(event_counts: Counter[_Event]) -> list[str]:
    most_frequent = event_counts.most_common(_MAX_EVENTS)
    shown = [f"{count} x {_describe_event(event)}" for event, count in most_frequent]
    hidden_events = len(event_counts) - len(most_frequent)
    if hidden_events == 0:
        return shown
    hidden_lines = event_counts.total() - sum(count for _, count in most_frequent)
    hidden_wording = "1 more event" if hidden_events == 1 else f"{hidden_events} more events"
    verb = "is" if hidden_events == 1 else "are"
    return [*shown, f"{hidden_wording} with {_line_count(hidden_lines)} {verb} not shown"]


def _describe_event(event: _Event) -> str:
    name = _NO_EVENT_NAME if event.name is None else clean_outside_text(event.name)
    return f"{event.level}: {name}"


def _describe_match_count(matching_count: int) -> str:
    if matching_count == 0:
        return "No line matches."
    verb = "matches" if matching_count == 1 else "match"
    summary = f"{_line_count(matching_count)} {verb}"
    if matching_count <= _MAX_LINES:
        return summary
    return f"{summary}; the {_MAX_LINES} oldest follow"


def _describe_unknown_level(line_count: int) -> list[str]:
    if line_count == 0:
        return []
    verb = "was" if line_count == 1 else "were"
    return [f"{_line_count(line_count)} of level unknown {verb} left out"]


def _describe_line(line: _LogLine) -> str:
    return f"{format_time(line.logged_at)} {line.level}: {clean_outside_text(line.text)}"


def _line_count(count: int) -> str:
    return "1 line" if count == 1 else f"{count} lines"


class _EventLabels(BaseModel):
    # Loki leaves out a label that is empty.
    event: str = ""
    detected_level: str = LogLevel.UNKNOWN


class _CountSample(BaseModel):
    metric: _EventLabels
    value: tuple[float, int]

    @property
    def count(self) -> int:
        _measured_at, count = self.value
        return count


class _CountsResult(BaseModel):
    result: list[_CountSample]


class _CountsAnswer(BaseModel):
    data: _CountsResult


class _StreamLabels(BaseModel):
    detected_level: str = LogLevel.UNKNOWN


class _LogStream(BaseModel):
    stream: _StreamLabels
    values: list[tuple[int, str]]


class _LinesResult(BaseModel):
    result: list[_LogStream]


class _LinesAnswer(BaseModel):
    data: _LinesResult
