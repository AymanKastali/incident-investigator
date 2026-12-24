import json
from datetime import timedelta

import httpx2
import pytest

from incident_investigator.source_tools import Service
from incident_investigator.source_tools.failures import CouldNotCheckError
from incident_investigator.source_tools.logs import LogLevel, count_log_events, search_logs
from incident_investigator.source_tools.period import format_time

pytestmark = pytest.mark.anyio

PAYMENTS = Service.PAYMENTS
NOTHING_COLLECTED = "payments logged nothing in this period, or its logs were not collected."


@pytest.fixture
async def loki(loki_url):
    async with httpx2.AsyncClient(base_url=loki_url) as loki:
        yield loki


def _entry(event, level="info", **fields):
    return json.dumps({"event": event, "level": level, **fields})


async def test_counts_events_by_level_most_frequent_first(loki, log_minutes):
    log_minutes.send(_entry("provider did not respond", "error"))
    log_minutes.send(*[_entry("payment succeeded", order=number) for number in range(3)], seconds=2)

    result = await count_log_events(loki, PAYMENTS, log_minutes.period)

    first_line, collected, *events = result.splitlines()
    assert first_line == f"Log events of payments from {log_minutes.period}"
    assert collected.startswith("4 lines collected from the service, the first at ")
    assert events == ["3 x info: payment succeeded", "1 x error: provider did not respond"]


async def test_counts_lines_without_an_event_name_as_their_own_entry(loki, log_minutes):
    log_minutes.send("Traceback (most recent call last):", '{"noevent":1}', '{"event": ""}', "")

    result = await count_log_events(loki, PAYMENTS, log_minutes.period)

    assert result.splitlines()[2:] == [
        "4 x unknown: (no event name, for example a line that is not JSON)"
    ]


async def test_shows_20_events_and_says_what_is_left_out(loki, log_minutes):
    log_minutes.send(*[_entry(f"event {number}") for number in range(25)])

    result = await count_log_events(loki, PAYMENTS, log_minutes.period)

    lines = result.splitlines()
    assert len([line for line in lines if line.startswith("1 x info: event ")]) == 20
    assert "5 more events with 5 lines are not shown" in lines


async def test_too_many_different_events_is_a_failed_check(loki, log_minutes):
    log_minutes.send(*[_entry(f"event {number}") for number in range(501)])

    with pytest.raises(CouldNotCheckError):
        await count_log_events(loki, PAYMENTS, log_minutes.period)


async def test_finds_the_oldest_lines(loki, log_minutes):
    levels = ["info", "error"] * 6
    log_minutes.send(
        *[f'{{"level":"{level}","n":{number}}}' for number, level in enumerate(levels)]
    )

    result = await search_logs(loki, PAYMENTS, log_minutes.period, None, None)

    first_line, _, summary, *lines = result.splitlines()
    assert first_line == f"Log lines of payments from {log_minutes.period}"
    assert summary == "12 lines match; the 10 oldest follow"
    first_at = log_minutes.period.start + timedelta(seconds=1)
    assert lines == [
        f"{format_time(first_at + timedelta(milliseconds=number))} {level}:"
        f' {{"level":"{level}","n":{number}}}'
        for number, level in enumerate(levels[:10])
    ]


@pytest.mark.parametrize("level", LogLevel)
async def test_finds_the_lines_of_each_level(loki, log_minutes, level):
    # Python's name for the level that Loki calls "warn".
    logged_level = "warning" if level is LogLevel.WARN else level.value
    log_minutes.send(_entry("wanted", logged_level), _entry("other", "debug"))

    result = await search_logs(loki, PAYMENTS, log_minutes.period, level, None)

    lines = result.splitlines()
    assert lines[0] == f"Log lines of payments, level {level}, from {log_minutes.period}"
    assert "1 line matches" in lines
    assert "wanted" in lines[-1]
    assert "other" not in result


async def test_search_text_cannot_change_the_query(loki, log_minutes):
    text = 'x "q" 😀 } | drop'
    log_minutes.send(f"before {text} after", "another line")

    async def search(text):
        return await search_logs(loki, PAYMENTS, log_minutes.period, None, text)

    found = await search(text)
    assert "1 line matches" in found.splitlines()
    assert "before" in found
    assert "another line" not in found
    assert "No line matches." in await search(".*")
    assert "No line matches." in await search("ANOTHER")


async def test_never_repeats_the_search_text(loki, log_minutes):
    log_minutes.send("all is well")

    result = await search_logs(loki, PAYMENTS, log_minutes.period, None, "database down")

    assert "database" not in result
    assert "down" not in result


async def test_no_match_says_how_much_was_logged(loki, log_minutes):
    log_minutes.send("one", "two", "three")

    result = await search_logs(loki, PAYMENTS, log_minutes.period, None, "four")

    _, collected, *rest = result.splitlines()
    assert collected.startswith("3 lines collected from the service")
    assert rest == ["No line matches."]


async def test_nothing_collected_is_not_the_same_as_no_errors(loki, log_minutes):
    counted = await count_log_events(loki, PAYMENTS, log_minutes.period)
    found = await search_logs(loki, PAYMENTS, log_minutes.period, LogLevel.ERROR, "x")

    assert counted.splitlines()[1:] == [NOTHING_COLLECTED]
    assert found.splitlines()[1:] == [NOTHING_COLLECTED]


async def test_shows_when_collection_stopped(loki, log_minutes):
    log_minutes.send("first", seconds=1)
    log_minutes.send("middle", seconds=10)
    log_minutes.send("last", seconds=50)

    counted = await count_log_events(loki, PAYMENTS, log_minutes.period)
    found = await search_logs(loki, PAYMENTS, log_minutes.period, None, "middle")

    first_at = format_time(log_minutes.period.start + timedelta(seconds=1))
    last_at = format_time(log_minutes.period.start + timedelta(seconds=50))
    collected = (
        f"3 lines collected from the service, the first at {first_at}, the last at {last_at}"
    )
    assert counted.splitlines()[1] == collected
    assert found.splitlines()[1] == collected


async def test_a_search_by_level_counts_lines_of_unknown_level(loki, log_minutes):
    log_minutes.send(_entry("it failed", "error"), "Traceback: it failed", "something else")

    async def search(level):
        return await search_logs(loki, PAYMENTS, log_minutes.period, level, "it failed")

    assert "1 line of level unknown was left out" in (await search(LogLevel.ERROR)).splitlines()
    assert "left out" not in await search(None)
    assert "left out" not in await search(LogLevel.UNKNOWN)


async def test_cleans_lines_and_event_names(loki, log_minutes):
    log_minutes.send(_entry("login password=abc"))

    counted = await count_log_events(loki, PAYMENTS, log_minutes.period)
    found = await search_logs(loki, PAYMENTS, log_minutes.period, None, None)

    assert "login password=[secret removed]" in counted
    assert "login password=[secret removed]" in found
    assert "abc" not in counted + found


@pytest.mark.parametrize("answer", ["{}", "<html></html>"])
async def test_an_unreadable_answer_is_a_failed_check(log_minutes, answer):
    transport = httpx2.MockTransport(lambda _request: httpx2.Response(200, text=answer))
    async with httpx2.AsyncClient(transport=transport, base_url="http://loki") as loki:
        with pytest.raises(CouldNotCheckError, match="Could not check the logs: its answer"):
            await count_log_events(loki, PAYMENTS, log_minutes.period)
        with pytest.raises(CouldNotCheckError, match="Could not check the logs: its answer"):
            await search_logs(loki, PAYMENTS, log_minutes.period, None, None)
