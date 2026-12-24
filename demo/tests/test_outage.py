import os
from datetime import UTC, datetime, timedelta

import pytest

from payment_demo.outage import Outage


@pytest.fixture
def marker(tmp_path):
    return tmp_path / "started"


@pytest.fixture
def outage(marker):
    return Outage(marker)


def test_no_outage_by_default(outage):
    assert outage.started_at() is None


def test_started_outage_has_a_start_time(outage):
    outage.start()

    started_at = outage.started_at()
    assert started_at.utcoffset() == timedelta(0)
    assert abs(datetime.now(UTC) - started_at) < timedelta(seconds=1)


def test_starting_twice_keeps_the_first_start_time(outage, marker):
    outage.start()
    an_hour_ago = datetime.now(UTC) - timedelta(hours=1)
    os.utime(marker, (an_hour_ago.timestamp(), an_hour_ago.timestamp()))

    outage.start()

    assert abs(outage.started_at() - an_hour_ago) < timedelta(seconds=1)


def test_ended_outage_is_over(outage):
    outage.start()

    outage.end()

    assert outage.started_at() is None


def test_ending_twice_is_harmless(outage):
    outage.start()
    outage.end()

    outage.end()

    assert outage.started_at() is None
