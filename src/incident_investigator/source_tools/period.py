"""The period a tool is asked about."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from mcp.server.mcpserver.exceptions import ToolError

_LONGEST_PERIOD = timedelta(hours=24)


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
        period_end = now if end is None else end
        if period_end > now:
            message = f"end must not be later than now, {format_time(now)}"
            raise RefusedArgumentError(message)
        if start >= period_end:
            message = f"start must be before the end of the period, {format_time(period_end)}"
            raise RefusedArgumentError(message)
        if period_end - start > _LONGEST_PERIOD:
            message = "a period may be at most 24 hours long"
            raise RefusedArgumentError(message)
        # Converted only now, because converting a time in year 1 can overflow.
        return cls(start.astimezone(UTC), period_end.astimezone(UTC))

    def __str__(self) -> str:
        return f"{format_time(self.start)} to {format_time(self.end)}"


def format_time(moment: datetime) -> str:
    """Return the time in UTC with milliseconds, such as 2026-12-24T06:15:21.099Z."""
    utc_time = moment.astimezone(UTC).replace(tzinfo=None)
    return utc_time.isoformat(timespec="milliseconds") + "Z"
