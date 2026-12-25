"""The period a tool is asked about."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from mcp.server.mcpserver.exceptions import ToolError

LONGEST_PERIOD_HOURS = 24
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class RefusedArgumentError(ToolError):
    """An argument is not allowed. The message says what is, so the model can correct itself."""


@dataclass(frozen=True)
class Period:
    """Both times are in UTC."""

    start: datetime
    end: datetime

    @classmethod
    def from_arguments(cls, start: datetime, end: datetime | None, now: datetime) -> Period:
        """Build a period that has passed. Without an end it runs until now."""
        utc_start = _to_utc_or_refuse(start)
        utc_end = _to_utc_or_refuse(now if end is None else end)
        if utc_end > now:
            message = f"end must not be later than now, {format_time(now)}"
            raise RefusedArgumentError(message)
        if utc_start >= utc_end:
            message = f"start must be before the end of the period, {format_time(utc_end)}"
            raise RefusedArgumentError(message)
        if utc_end - utc_start > timedelta(hours=LONGEST_PERIOD_HOURS):
            message = f"a period may be at most {LONGEST_PERIOD_HOURS} hours long"
            raise RefusedArgumentError(message)
        return cls(utc_start, utc_end)

    def __str__(self) -> str:
        return f"{format_time(self.start)} to {format_time(self.end)}"


def _to_utc_or_refuse(moment: datetime) -> datetime:
    try:
        return to_utc(moment)
    except ValueError as error:
        message = f"start and end {error}"
        raise RefusedArgumentError(message) from error


def to_utc(moment: datetime) -> datetime:
    """Raises ValueError if the time in UTC is outside the years that Python can represent."""
    try:
        return moment.astimezone(UTC)
    except OverflowError:
        message = "must be in the years 1 to 9999 in UTC"
        raise ValueError(message) from None


def format_time(moment: datetime) -> str:
    """Return the time in UTC with milliseconds, such as 2026-12-24T06:15:21.099Z."""
    utc_time = moment.astimezone(UTC).replace(tzinfo=None)
    return utc_time.isoformat(timespec="milliseconds") + "Z"
