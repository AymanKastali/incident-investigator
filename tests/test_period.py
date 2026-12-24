from datetime import UTC, datetime, timedelta, timezone

import pytest

from incident_investigator.source_tools.period import Period, RefusedArgumentError, format_time

NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)
HOUR = timedelta(hours=1)
SECOND = timedelta(seconds=1)


def test_without_an_end_it_runs_until_now():
    period = Period.from_arguments(NOW - HOUR, None, NOW)

    assert (period.start, period.end) == (NOW - HOUR, NOW)


def test_another_time_zone_becomes_utc():
    dubai = timezone(timedelta(hours=4))
    start = datetime(2026, 12, 24, 14, tzinfo=dubai)
    end = datetime(2026, 12, 24, 15, tzinfo=dubai)

    period = Period.from_arguments(start, end, NOW)

    assert str(period) == "2026-12-24T10:00:00.000Z to 2026-12-24T11:00:00.000Z"
    assert period.start.tzinfo is UTC
    assert period.end.tzinfo is UTC


def test_exactly_24_hours_is_accepted():
    period = Period.from_arguments(NOW - 24 * HOUR, NOW, NOW)

    assert period.end - period.start == 24 * HOUR


@pytest.mark.parametrize(
    ("start", "end", "allowed"),
    [
        pytest.param(NOW - HOUR, NOW - HOUR, "start must be before", id="empty"),
        pytest.param(NOW - HOUR, NOW - 2 * HOUR, "start must be before", id="reversed"),
        pytest.param(NOW - HOUR, NOW + SECOND, "end must not be later than now", id="future-end"),
        pytest.param(NOW + SECOND, None, "start must be before", id="future-start"),
        pytest.param(NOW - 24 * HOUR - SECOND, NOW, "at most 24 hours", id="too-long"),
        pytest.param(
            datetime(1, 1, 1, tzinfo=timezone(timedelta(hours=14))),
            None,
            "years 1 to 9999",
            id="start-before-year-1-in-utc",
        ),
        pytest.param(
            NOW - HOUR,
            datetime(1, 1, 1, tzinfo=timezone(timedelta(hours=5))),
            "years 1 to 9999",
            id="end-before-year-1-in-utc",
        ),
        pytest.param(
            datetime(1, 1, 1, 0, tzinfo=timezone(timedelta(hours=5))),
            datetime(1, 1, 1, 1, tzinfo=timezone(timedelta(hours=5))),
            "years 1 to 9999",
            id="both-before-year-1-in-utc",
        ),
    ],
)
def test_refuses_a_period_and_says_what_is_allowed(start, end, allowed):
    with pytest.raises(RefusedArgumentError, match=allowed):
        Period.from_arguments(start, end, NOW)


def test_formats_a_time_in_utc_with_milliseconds():
    moment = datetime(2026, 12, 24, 6, 15, 21, 99_500, tzinfo=UTC)

    assert format_time(moment) == "2026-12-24T06:15:21.099Z"
