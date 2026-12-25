import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from incident_investigator.investigation.state import Alert
from incident_investigator.webhook.alert_storage import (
    AlertInvestigation,
    FingerprintedAlert,
    InvestigationStatus,
    ReceivedAlert,
    StartedInvestigation,
    StorageResult,
    fail_interrupted_investigations,
    find_newest_investigation,
    set_investigation_status,
    start_oldest_waiting,
    store_alerts,
)

pytestmark = pytest.mark.anyio

STARTED_AT = datetime(2026, 12, 24, 6, 15, 21, 99123, tzinfo=UTC)


def _fired(fingerprint, *, starts_after=timedelta(0), **alert):
    values = {"name": "OrdersFailing", "service": "checkout", "summary": "Orders fail.", **alert}
    return FingerprintedAlert(fingerprint, Alert(**values, started_at=STARTED_AT + starts_after))


A = _fired("a" * 16)
B = _fired("b" * 16)
C = _fired("c" * 16)
ORDERS_FAILING = _fired("d" * 16, summary="100% of orders are failing.")
PAYMENTS_DOWN = _fired(
    "e" * 16,
    starts_after=timedelta(seconds=15),
    name="ServiceDown",
    service="payments",
    summary="Prometheus cannot read payments.",
)
BOTH_ALERTS = (
    "100% of orders are failing."
    " Also firing: ServiceDown (payments): Prometheus cannot read payments."
)


@pytest.fixture
def investigation_of(read_all):
    async def find(fired_alert):
        (investigation_id,) = [
            received.investigation_id
            for received in await read_all(ReceivedAlert)
            if (received.fingerprint, received.starts_at)
            == (fired_alert.fingerprint, fired_alert.alert.started_at)
        ]
        return investigation_id

    return find


async def test_unknown_alerts_start_one_investigation(sessions, read_all, investigation_of):
    stored = await store_alerts(sessions, [A, B])

    (investigation,) = await read_all(AlertInvestigation)
    assert investigation.status == "waiting"
    assert abs(datetime.now(UTC) - investigation.received_at) < timedelta(minutes=1)
    assert stored == StorageResult(investigation.id, 2, is_new_investigation=True)
    assert await investigation_of(A) == await investigation_of(B) == investigation.id


async def test_known_alerts_change_nothing(sessions, read_all):
    first = await store_alerts(sessions, [A, B])

    second = await store_alerts(sessions, [A, B])

    assert second == StorageResult(first.investigation_id, 0, is_new_investigation=False)
    assert len(await read_all(AlertInvestigation)) == 1
    assert len(await read_all(ReceivedAlert)) == 2


async def test_an_alert_listed_twice_is_stored_once(sessions, read_all):
    stored = await store_alerts(sessions, [A, A])

    assert stored.new_alert_count == 1
    assert len(await read_all(ReceivedAlert)) == 1


async def test_a_new_alert_joins_the_investigation_of_a_known_one(
    sessions, read_all, investigation_of
):
    first = await store_alerts(sessions, [A])

    second = await store_alerts(sessions, [A, B])

    assert second == StorageResult(first.investigation_id, 1, is_new_investigation=False)
    assert len(await read_all(AlertInvestigation)) == 1
    assert await investigation_of(B) == first.investigation_id


async def test_the_same_alert_with_a_new_start_is_a_new_investigation(sessions, read_all):
    await store_alerts(sessions, [A])

    second = await store_alerts(sessions, [_fired(A.fingerprint, starts_after=timedelta(hours=1))])

    assert second.is_new_investigation
    assert len(await read_all(AlertInvestigation)) == 2


async def test_known_alerts_of_two_investigations_join_the_newest(sessions, investigation_of):
    await store_alerts(sessions, [A])
    newest = await store_alerts(sessions, [B])

    joined = await store_alerts(sessions, [A, B, C])

    assert joined == StorageResult(newest.investigation_id, 1, is_new_investigation=False)
    assert await investigation_of(C) == newest.investigation_id


async def test_identical_requests_at_once_start_one_investigation(sessions, read_all):
    outcomes = await asyncio.gather(
        *[store_alerts(sessions, [A, B]) for _ in range(2)], return_exceptions=True
    )

    errors = [outcome for outcome in outcomes if isinstance(outcome, BaseException)]
    assert all(isinstance(error, IntegrityError) for error in errors)
    assert len(await read_all(AlertInvestigation)) == 1
    assert len(await read_all(ReceivedAlert)) == 2


async def test_texts_are_cleaned_before_storing(sessions, read_all):
    alert = {
        "name": "Orders\x00Failing",
        "service": "check\x00out",
        "summary": "orders\x00\nfail password=hunter2",
    }

    await store_alerts(sessions, [_fired("a" * 16, **alert)])

    (received,) = await read_all(ReceivedAlert)
    assert (received.name, received.service) == ("OrdersFailing", "checkout")
    assert received.summary == "orders fail password=[secret removed]"


async def test_the_oldest_waiting_one_starts(sessions, read_all):
    first = await store_alerts(sessions, [A])
    second = await store_alerts(sessions, [B])

    assert await start_oldest_waiting(sessions) == StartedInvestigation(
        first.investigation_id, A.alert
    )
    statuses = {row.id: row.status for row in await read_all(AlertInvestigation)}
    assert statuses == {first.investigation_id: "running", second.investigation_id: "waiting"}
    assert await start_oldest_waiting(sessions) == StartedInvestigation(
        second.investigation_id, B.alert
    )
    assert await start_oldest_waiting(sessions) is None


async def test_the_first_alert_names_the_others(sessions):
    await store_alerts(sessions, [PAYMENTS_DOWN, ORDERS_FAILING])

    waiting = await start_oldest_waiting(sessions)

    assert waiting is not None
    assert waiting.alert == Alert(
        name="OrdersFailing", service="checkout", summary=BOTH_ALERTS, started_at=STARTED_AT
    )


async def test_an_alert_that_joins_while_waiting_is_included(sessions):
    await store_alerts(sessions, [ORDERS_FAILING])
    await store_alerts(sessions, [ORDERS_FAILING, PAYMENTS_DOWN])

    waiting = await start_oldest_waiting(sessions)

    assert waiting is not None
    assert waiting.alert.summary == BOTH_ALERTS


async def test_interrupted_ones_fail(sessions, read_all):
    ids = {status: uuid4() for status in InvestigationStatus}
    async with sessions() as session, session.begin():
        session.add_all(
            AlertInvestigation(id=investigation_id, status=status)
            for status, investigation_id in ids.items()
        )

    interrupted = await fail_interrupted_investigations(sessions)

    assert interrupted == [ids[InvestigationStatus.RUNNING]]
    statuses = {row.id: row.status for row in await read_all(AlertInvestigation)}
    assert statuses == {
        ids[InvestigationStatus.WAITING]: "waiting",
        ids[InvestigationStatus.RUNNING]: "failed",
        ids[InvestigationStatus.FINISHED]: "finished",
        ids[InvestigationStatus.FAILED]: "failed",
    }


async def test_finds_the_newest(sessions):
    assert await find_newest_investigation(sessions) is None
    await store_alerts(sessions, [A])
    second = await store_alerts(sessions, [B])
    await set_investigation_status(sessions, second.investigation_id, InvestigationStatus.FINISHED)

    newest = await find_newest_investigation(sessions)

    assert newest is not None
    assert (newest.id, newest.status) == (second.investigation_id, "finished")
