from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from incident_investigator.source_tools.deploys import list_deploys
from incident_investigator.source_tools.failures import CouldNotCheckError
from incident_investigator.source_tools.period import Period

pytestmark = pytest.mark.anyio

START = datetime(2026, 12, 24, 6, tzinfo=UTC)
PERIOD = Period(START, START + timedelta(hours=1))


@pytest.fixture
def record_deploy(demo_database_url):
    with psycopg.connect(demo_database_url, autocommit=True) as connection:
        connection.execute("TRUNCATE deploys")

        def record(service, version, minutes_after_start):
            deployed_at = START + timedelta(minutes=minutes_after_start)
            connection.execute(
                "INSERT INTO deploys (service, version, deployed_at) VALUES (%s, %s, %s)",
                (service, version, deployed_at),
            )

        yield record


async def test_lists_deploys_newest_first(record_deploy, demo_reader_url):
    record_deploy("checkout", "too-early", -1)
    record_deploy("payments", "1.4.2", 10)
    record_deploy("checkout", "2.0.0", 20)
    record_deploy("checkout", "too-late", 61)

    answer = await list_deploys(demo_reader_url, PERIOD)

    assert answer.text.splitlines() == [
        f"Deploys of checkout and payments from {PERIOD}",
        "2026-12-24T06:20:00.000Z checkout 2.0.0",
        "2026-12-24T06:10:00.000Z payments 1.4.2",
    ]


@pytest.mark.usefixtures("record_deploy")
async def test_says_when_there_were_none(demo_reader_url):
    answer = await list_deploys(demo_reader_url, PERIOD)

    assert answer.text.splitlines()[1:] == ["No deploys were recorded in this period."]
    assert answer.missing_data == ()


async def test_shows_20_and_says_how_many_there_are(record_deploy, demo_reader_url):
    for number in range(23):
        record_deploy("payments", f"1.0.{number}", number)

    _, summary, *deploys = (await list_deploys(demo_reader_url, PERIOD)).text.splitlines()

    assert summary == "23 deploys; the 20 newest follow"
    assert len(deploys) == 20
    assert deploys[0].endswith("1.0.22")
    assert deploys[-1].endswith("1.0.3")


async def test_cleans_the_version(record_deploy, demo_reader_url):
    record_deploy("payments", "1.4.2\npassword=abc", 10)

    answer = await list_deploys(demo_reader_url, PERIOD)

    assert answer.text.splitlines()[1:] == [
        "2026-12-24T06:10:00.000Z payments 1.4.2 password=[secret removed]"
    ]


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO deploys (service, version) VALUES ('payments', '1')",
        "UPDATE deploys SET version = '1'",
        "DELETE FROM deploys",
        "SELECT * FROM orders",
        "CREATE TABLE mine (id integer)",
        "CREATE TEMP TABLE mine (id integer)",
    ],
)
def test_the_reader_can_do_nothing_else(demo_reader_url, statement):
    with (
        psycopg.connect(demo_reader_url) as connection,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        connection.execute(statement)


def test_a_slow_query_is_stopped(demo_reader_url):
    with psycopg.connect(demo_reader_url) as connection:
        assert connection.execute("SHOW statement_timeout").fetchone() == ("5s",)


async def test_a_wrong_password_is_a_failed_check(demo_reader_url):
    with pytest.raises(CouldNotCheckError) as caught:
        await list_deploys(make_conninfo(demo_reader_url, password="wrong"), PERIOD)

    assert str(caught.value) == (
        "Could not check the deploy history: it could not be reached or refused the login"
    )
