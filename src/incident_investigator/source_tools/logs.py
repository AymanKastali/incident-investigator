"""Reads the services' logs from Loki."""

import json
import math
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel

from incident_investigator.source_tools.failures import checking
from incident_investigator.source_tools.outside_text import clean_outside_text
from incident_investigator.source_tools.period import EPOCH, Period, format_time
from incident_investigator.source_tools.query_api import Answer, fetch_results
from incident_investigator.source_tools.tool_answer import ToolAnswer

if TYPE_CHECKING:
    import httpx2

    from incident_investigator.source_tools import Service

_MAX_LINES = 10
_MAX_EVENTS = 20
# A longer stretch without lines at either end of the period counts as missing data.
_LONGEST_SILENCE = timedelta(minutes=1)

_SOURCE = "the logs"
_NO_EVENT_NAME = "(no event name, for example a line that is not JSON)"


class LogLevel(StrEnum):
    """The levels as Loki detects them. It turns "warning" into "warn"."""

    INFO = "info"
    WARN = "warn"
    ERROR = "error"
    CRITICAL = "critical"
    UNKNOWN = "unknown"


async def count_log_events(
    loki: httpx2.AsyncClient, service: Service, period: Period
) -> ToolAnswer:
    """Describe the different log events of a service, most frequent first."""
    logs = _ServiceLogs(loki, service, period)
    async with checking(_SOURCE):
        collected = await logs.summarize_collected()
        event_counts = await logs.count_events()
    lines = [
        f"Log events of {service} from {period}",
        _describe_collected(service, collected),
        *_describe_events(event_counts),
    ]
    return ToolAnswer("\n".join(lines), _describe_missing_data(service, period, collected))


async def search_logs(
    loki: httpx2.AsyncClient,
    service: Service,
    period: Period,
    level: LogLevel | None,
    text: str | None,
) -> ToolAnswer:
    """Describe the lines that match, oldest first. The search text is not in the result."""
    level_wording = "" if level is None else f", level {level},"
    first_line = f"Log lines of {service}{level_wording} from {period}"
    logs = _ServiceLogs(loki, service, period)
    async with checking(_SOURCE):
        collected = await logs.summarize_collected()
        missing_data = _describe_missing_data(service, period, collected)
        if collected is None:
            nothing_collected = f"{first_line}\n{_describe_collected(service, collected)}"
            return ToolAnswer(nothing_collected, missing_data)
        line_filter = _LineFilter(level, text)
        matching_count = await logs.count_lines(line_filter)
        oldest_lines = await logs.read_lines(line_filter, "forward", _MAX_LINES)
        unknown_level_count = await _count_left_out_unknown_level(logs, line_filter)
    lines = [
        first_line,
        _describe_collected(service, collected),
        _describe_match_count(matching_count),
        *_describe_unknown_level(unknown_level_count),
        *(_describe_line(line) for line in oldest_lines),
    ]
    return ToolAnswer("\n".join(lines), missing_data)


def _describe_missing_data(
    service: Service, period: Period, collected: _CollectedLines | None
) -> tuple[str, ...]:
    """Describe each stretch without lines that is too long to be normal.

    Only the start and the end of the period are checked, not a silence between two lines.
    """
    if collected is None:
        return (f"{service} logged nothing from {period}, or its logs were not collected.",)
    before_first_line = Period(period.start, collected.first_at)
    after_last_line = Period(collected.last_at, period.end)
    return tuple(
        f"No log line of {service} was collected from {silence}:"
        " it logged nothing, or its logs were not collected."
        for silence in (before_first_line, after_last_line)
        if silence.end - silence.start > _LONGEST_SILENCE
    )


async def _count_left_out_unknown_level(logs: _ServiceLogs, line_filter: _LineFilter) -> int:
    """Count the lines that only the level kept out of a search, because Loki found no level."""
    if line_filter.level in (None, LogLevel.UNKNOWN):
        return 0
    unknown_level_filter = replace(line_filter, level=LogLevel.UNKNOWN)
    return await logs.count_lines(unknown_level_filter)


@dataclass(frozen=True)
class _LineFilter:
    """Which lines to look at. Without a level or a text, every line."""

    level: LogLevel | None = None
    text: str | None = None

    def to_query(self) -> str:
        """Return the filter in Loki's query language, to follow a selector."""
        level_filter = "" if self.level is None else f' | detected_level="{self.level}"'
        # JSON escapes quotes and backslashes the way Loki's query language expects, but not the
        # surrogate pairs it would write for an emoji.
        text_filter = (
            "" if self.text is None else f" |= {json.dumps(self.text, ensure_ascii=False)}"
        )
        return level_filter + text_filter


_EVERY_LINE = _LineFilter()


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
        first_lines = await self.read_lines(_EVERY_LINE, "forward", 1)
        last_lines = await self.read_lines(_EVERY_LINE, "backward", 1)
        if not first_lines or not last_lines:
            return None
        line_count = await self.count_lines(_EVERY_LINE)
        return _CollectedLines(line_count, first_lines[0].logged_at, last_lines[0].logged_at)

    async def count_lines(self, line_filter: _LineFilter) -> int:
        counts = await self._query_counts(
            f"sum(count_over_time({self._selector}{line_filter.to_query()} {self._range}))"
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
            # An event name that is empty counts as none.
            event_name = sample.metric.event or None
            event = _Event(sample.metric.detected_level, event_name)
            lines_by_event[event] += sample.count
        return lines_by_event

    async def read_lines(
        self, line_filter: _LineFilter, direction: Literal["forward", "backward"], limit: int
    ) -> list[_LogLine]:
        """Read lines in time order: the oldest ones going forward, the newest going backward."""
        streams = await fetch_results(
            self.loki,
            "/loki/api/v1/query_range",
            {
                "query": self._selector + line_filter.to_query(),
                # One nanosecond later than the period, because here Loki includes the start and
                # not the end. In a count it does the opposite.
                "start": _to_nanoseconds(self.period.start) + 1,
                "end": _to_nanoseconds(self.period.end) + 1,
                "direction": direction,
                "limit": limit,
            },
            Answer[_LogStream],
        )
        lines = [
            _LogLine(_from_nanoseconds(logged_at), stream.stream.detected_level, text)
            for stream in streams
            for logged_at, text in stream.values
        ]
        return sorted(lines, key=lambda line: line.logged_at)

    async def _query_counts(self, query: str) -> list[_CountSample]:
        return await fetch_results(
            self.loki,
            "/loki/api/v1/query",
            {"query": query, "time": _to_nanoseconds(self.period.end)},
            Answer[_CountSample],
        )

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
    microseconds = (moment - EPOCH) // timedelta(microseconds=1)
    return microseconds * 1000


def _from_nanoseconds(nanoseconds: int) -> datetime:
    return EPOCH + timedelta(microseconds=nanoseconds // 1000)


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
    hidden_event_count = len(event_counts) - len(most_frequent)
    if hidden_event_count == 0:
        return shown
    shown_line_count = sum(count for _, count in most_frequent)
    hidden_line_count = event_counts.total() - shown_line_count
    return [*shown, _describe_hidden_events(hidden_event_count, hidden_line_count)]


def _describe_hidden_events(event_count: int, line_count: int) -> str:
    lines = _line_count(line_count)
    if event_count == 1:
        return f"1 more event with {lines} is not shown"
    return f"{event_count} more events with {lines} are not shown"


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
    # Loki leaves out the label of a line without an event name, but sends one that is empty.
    event: str | None = None
    detected_level: str = LogLevel.UNKNOWN


class _CountSample(BaseModel):
    metric: _EventLabels
    value: tuple[float, int]

    @property
    def count(self) -> int:
        _measured_at, count = self.value
        return count


class _StreamLabels(BaseModel):
    detected_level: str = LogLevel.UNKNOWN


class _LogStream(BaseModel):
    stream: _StreamLabels
    values: list[tuple[int, str]]
