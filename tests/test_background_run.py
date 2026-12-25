import asyncio
import json
import sys
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy.exc import OperationalError

from incident_investigator.investigation.checkpoints import open_checkpointer
from incident_investigator.investigation.investigator import Investigator
from incident_investigator.investigation.state import Alert
from incident_investigator.investigation.workers import Dependencies
from incident_investigator.json_logging import configure_logging
from incident_investigator.webhook import background_run
from incident_investigator.webhook.alert_storage import (
    AlertInvestigation,
    FingerprintedAlert,
    InvestigationStatus,
    start_oldest_waiting,
    store_alerts,
)
from incident_investigator.webhook.background_run import run_waiting_investigations

pytestmark = pytest.mark.anyio

STARTED_AT = datetime.now(UTC) - timedelta(minutes=5)


class FakeInvestigate:
    """Records what it is called with. A test sets what a call does."""

    def __init__(self):
        self.investigation_ids = []
        self.act = lambda _number: None

    async def __call__(self, investigation_id, _alert):
        self.investigation_ids.append(investigation_id)
        outcome = self.act(len(self.investigation_ids))
        if outcome is not None:
            await outcome


@pytest.fixture
def investigate():
    return FakeInvestigate()


@pytest.fixture
def investigation_stored():
    return asyncio.Event()


@pytest.fixture
def store(sessions):
    """Store one alert that no other notification holds, and return its investigation's ID."""

    async def store_one(started_at=STARTED_AT):
        alert = Alert(
            name="OrdersFailing", service="checkout", summary="Orders fail.", started_at=started_at
        )
        stored = await store_alerts(sessions, [FingerprintedAlert(uuid4().hex[:16], alert)])
        return stored.investigation_id

    return store_one


@pytest.fixture
def statuses(read_all):
    async def read():
        return {row.id: row.status for row in await read_all(AlertInvestigation)}

    return read


@pytest.fixture
def wait_for_statuses(statuses):
    async def wait(expected):
        async with asyncio.timeout(10):
            # The database cannot tell us, so this has to ask again and again.
            while await statuses() != expected:  # noqa: ASYNC110
                await asyncio.sleep(0.02)

    return wait


@pytest.fixture
def running(sessions, investigate, investigation_stored):
    """Run the background run while the block runs."""

    @asynccontextmanager
    async def run(investigate=investigate):
        task = asyncio.create_task(
            run_waiting_investigations(sessions, investigate, investigation_stored)
        )
        try:
            yield task
        finally:
            task.cancel()
            await asyncio.wait([task])

    return run


async def test_runs_the_oldest_first(running, investigate, store, wait_for_statuses):
    first, second = await store(), await store()

    async with running():
        await wait_for_statuses({first: "finished", second: "finished"})

    assert investigate.investigation_ids == [first, second]


async def test_runs_one_at_a_time(running, investigate, store, statuses, wait_for_statuses):
    first, second = await store(), await store()
    has_started = asyncio.Event()
    may_finish = asyncio.Event()

    async def wait_in_the_first():
        has_started.set()
        await may_finish.wait()

    investigate.act = lambda number: wait_in_the_first() if number == 1 else None
    async with running(), asyncio.timeout(10):
        await has_started.wait()
        # Time in which a second one could start.
        await asyncio.sleep(0.2)
        assert await statuses() == {first: "running", second: "waiting"}
        assert investigate.investigation_ids == [first]
        may_finish.set()
        await wait_for_statuses({first: "finished", second: "finished"})


async def test_runs_one_stored_during_another(
    running, investigate, investigation_stored, store, wait_for_statuses
):
    first = await store()
    stored_during_the_first = []

    async def store_another():
        stored_during_the_first.append(await store())
        investigation_stored.set()

    investigate.act = lambda number: store_another() if number == 1 else None
    async with running(), asyncio.timeout(10):
        while len(investigate.investigation_ids) < 2:  # noqa: ASYNC110 - the fake has no event
            await asyncio.sleep(0.02)
        (second,) = stored_during_the_first
        await wait_for_statuses({first: "finished", second: "finished"})

    assert investigate.investigation_ids == [first, second]


async def test_wakes_up_for_a_new_one(running, investigation_stored, store, wait_for_statuses):
    async with running():
        # Time to find nothing and go to sleep.
        await asyncio.sleep(0.2)
        new = await store()
        investigation_stored.set()

        await wait_for_statuses({new: "finished"})


async def test_does_not_miss_one_stored_before_it_sleeps(
    running, investigation_stored, store, wait_for_statuses, monkeypatch
):
    stored = []

    async def store_one_after_finding_nothing(sessions):
        waiting = await start_oldest_waiting(sessions)
        if waiting is None and not stored:
            stored.append(await store())
            investigation_stored.set()
        return waiting

    monkeypatch.setattr(background_run, "start_oldest_waiting", store_one_after_finding_nothing)
    async with running(), asyncio.timeout(10):
        while not stored:  # noqa: ASYNC110 - the list has no event
            await asyncio.sleep(0.02)
        await wait_for_statuses({stored[0]: "finished"})


async def test_a_failed_one_does_not_stop_the_next(
    running, investigate, store, wait_for_statuses, capsys
):
    configure_logging(sys.stdout)
    first, second = await store(), await store()

    async def fail():
        message = "secret detail"
        raise RuntimeError(message)

    investigate.act = lambda number: fail() if number == 1 else None
    async with running():
        await wait_for_statuses({first: "failed", second: "finished"})

    output = capsys.readouterr().out
    entries = [json.loads(line) for line in output.splitlines()]
    (failure,) = [entry for entry in entries if entry["event"] == "investigation failed"]
    assert (failure["investigation_id"], failure["error"]) == (str(first), "RuntimeError")
    assert "secret detail" not in output


@pytest.fixture
async def real_investigate(source_tools, ollama, sessions, connection_string):
    """The real investigator, with a fake model and fake source tools."""
    ollama.answer_each_step()
    async with open_checkpointer(connection_string) as checkpointer:
        dependencies = Dependencies(source_tools, sessions, ollama.language_model())
        yield Investigator(dependencies, checkpointer).start


async def test_an_alert_from_the_future_fails_alone(
    running, real_investigate, store, wait_for_statuses, read_report
):
    from_tomorrow = await store(datetime.now(UTC) + timedelta(days=1))
    current = await store()

    async with running(real_investigate):
        await wait_for_statuses({from_tomorrow: "failed", current: "finished"})

    assert (await read_report(current)).alert.name == "OrdersFailing"


async def test_an_interrupted_one_fails_at_the_start(
    running, investigate, sessions, wait_for_statuses, capsys
):
    configure_logging(sys.stdout)
    interrupted = uuid4()
    async with sessions() as session, session.begin():
        session.add(AlertInvestigation(id=interrupted, status=InvestigationStatus.RUNNING))

    async with running():
        await wait_for_statuses({interrupted: "failed"})
        # Time in which it could still be called.
        await asyncio.sleep(0.2)

    assert investigate.investigation_ids == []
    (entry,) = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert entry["event"] == "investigation interrupted"
    assert entry["investigation_id"] == str(interrupted)


async def test_an_error_of_the_run_itself_escapes(running, store, monkeypatch):
    async def fail(*_):
        raise OperationalError(None, None, Exception())

    monkeypatch.setattr(background_run, "set_investigation_status", fail)
    await store()

    async with running() as task:
        await asyncio.wait([task], timeout=10)
        assert task.done()
        assert isinstance(task.exception(), OperationalError)
