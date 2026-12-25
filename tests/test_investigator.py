import asyncio
import json
import sys
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta, timezone
from uuid import uuid4

import httpx
import psycopg
import pytest
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from sqlalchemy import func, select

from incident_investigator.investigation import investigator as investigator_module
from incident_investigator.investigation.checkpoints import STATE_TYPES, open_checkpointer
from incident_investigator.investigation.investigator import (
    InvestigationExistsError,
    Investigator,
    ReportFailedError,
    incident_period,
)
from incident_investigator.investigation.planner import PlanningFailedError
from incident_investigator.investigation.report_storage import (
    SavedReport,
    save_or_return_first_report,
)
from incident_investigator.investigation.source_client import CheckedAnswer, ToolFailedError
from incident_investigator.investigation.state import (
    Alert,
    Category,
    Component,
    Confidence,
    GapKind,
    Inconclusive,
    InconclusiveReason,
    InvalidStateError,
    LikelyCause,
    PossibleCause,
    Worker,
    WorkerResult,
)
from incident_investigator.investigation.workers import Dependencies
from incident_investigator.json_logging import configure_logging
from incident_investigator.source_tools.period import Period

pytestmark = pytest.mark.anyio

ALERT = Alert(
    name="CheckoutErrors",
    service="checkout",
    summary="More than 5% of orders fail",
    started_at=datetime.now(UTC) - timedelta(minutes=5),
)
WORKER_OF_TOOL = {
    "count_log_events": Worker.LOGS,
    "search_logs": Worker.LOGS,
    "get_request_metrics": Worker.METRICS,
    "list_deploys": Worker.DEPLOYS,
    "get_provider_status": Worker.PROVIDER_STATUS,
}
ANSWER = CheckedAnswer("provider did not respond", [])
PROVIDER_OUTAGE = PossibleCause(category=Category.PROVIDER_OUTAGE, component=Component.PROVIDER)
SUBJECTS = {
    "the logs": Worker.LOGS,
    "the request metrics": Worker.METRICS,
    "the deploy history": Worker.DEPLOYS,
    "the provider's status page": Worker.PROVIDER_STATUS,
}


def _raise(error):
    raise error


def _bodies_asking_for(ollama, field):
    return [body for body in ollama.bodies if field in body["format"]["properties"]]


def _one_finding(body):
    """Answer a worker with a finding that names it, from its first piece of evidence."""
    instructions = body["messages"][0]["content"]
    (worker,) = [
        worker
        for subject, worker in SUBJECTS.items()
        if instructions.startswith(f"You check {subject} ")
    ]
    label = body["format"]["$defs"]["Citation"]["properties"]["evidence"]["enum"][0]
    finding = {
        "statement": f"Found by {worker}",
        "citations": [{"evidence": label, "quote": "did not respond"}],
        "observation": "problem",
    }
    return json.dumps({"findings": [finding]})


def _accept(body):
    """Answer the judge: every finding is true, and so is the cause."""
    (judged_finding,) = body["format"]["$defs"].values()
    judged = [
        {"finding": label, "comparison": "It matches.", "supported": True}
        for label in judged_finding["properties"]["finding"]["enum"]
    ]
    return json.dumps({"findings": judged, "reason": "It fits.", "cause_supported": True})


def _answer_with_an_outage(
    ollama, cause="provider_outage of provider", labels=("F1", "F4"), **answers
):
    """Every worker finds something. F1 is from the logs, F4 from the provider's status."""
    draft = {"explanation": "It is down.", "cause": cause, "findings": list(labels)}
    ollama.answer_each_step(
        **{"findings": _one_finding, "draft": json.dumps(draft), "verdict": _accept, **answers}
    )


@pytest.fixture
def open_investigator(source_tools, sessions, ollama, connection_string):
    """Open an investigator with its own checkpointer, as a new process would."""
    ollama.answer_each_step()

    @asynccontextmanager
    async def open_one(checkpointer_context=None):
        context = checkpointer_context or open_checkpointer(connection_string)
        async with context as checkpointer:
            dependencies = Dependencies(source_tools, sessions, ollama.language_model())
            yield Investigator(dependencies, checkpointer)

    return open_one


async def _saved_bytes(connection_string):
    """Return every value in the four checkpoint tables."""
    saved = []
    async with await psycopg.AsyncConnection.connect(connection_string) as connection:
        for query in (
            "SELECT * FROM checkpoints",
            "SELECT * FROM checkpoint_blobs",
            "SELECT * FROM checkpoint_writes",
            "SELECT * FROM checkpoint_migrations",
        ):
            rows = await (await connection.execute(query)).fetchall()
            saved += [
                value if isinstance(value, bytes) else str(value).encode()
                for row in rows
                for value in row
            ]
    return b"\n".join(saved)


async def _wait_for_saved_results(connection_string, count):
    # Without the empty list that a run starts with.
    query = """
        SELECT count(*) FROM checkpoint_writes
        WHERE channel = 'results' AND task_path NOT LIKE '%__start__'
    """
    async with (
        asyncio.timeout(10),
        await psycopg.AsyncConnection.connect(connection_string, autocommit=True) as connection,
    ):
        # The database cannot tell us, so this has to ask again and again.
        while (await (await connection.execute(query)).fetchone()) != (count,):  # noqa: ASYNC110
            await asyncio.sleep(0.02)


def test_the_incident_period():
    started_at = datetime(2026, 12, 24, 6, 15, tzinfo=UTC)
    quarter = timedelta(minutes=15)
    five_minutes_later = started_at + timedelta(minutes=5)

    old_alert = incident_period(started_at, started_at + timedelta(hours=1))
    new_alert = incident_period(started_at, five_minutes_later)

    assert old_alert == Period(started_at - quarter, started_at + quarter)
    assert new_alert == Period(started_at - quarter, five_minutes_later)


def test_the_incident_period_is_in_utc():
    two_hours_ahead = timezone(timedelta(hours=2))
    started_at = datetime(2026, 12, 24, 8, 15, tzinfo=two_hours_ahead)

    period = incident_period(started_at, started_at + timedelta(hours=1))

    assert (period.start.tzinfo, period.end.tzinfo) == (UTC, UTC)
    assert period.start == started_at - timedelta(minutes=15)


def test_an_alert_from_the_future_has_no_incident_period():
    now = datetime(2026, 12, 24, 6, 15, tzinfo=UTC)

    with pytest.raises(ValueError, match="in the future"):
        incident_period(now + timedelta(minutes=15), now)


async def test_a_run_without_findings_is_inconclusive(open_investigator, ollama):
    async with open_investigator() as investigator:
        report = await investigator.start(uuid4(), ALERT)

    assert report.outcome == Inconclusive(reason=InconclusiveReason.NO_FINDINGS)
    assert (report.other_findings, report.gaps) == ([], [])
    assert report.workers_without_problems == list(Worker)
    assert _bodies_asking_for(ollama, "cause") == []


async def test_a_run_returns_and_stores_a_report(open_investigator, ollama, read_report):
    _answer_with_an_outage(ollama)
    investigation_id = uuid4()

    async with open_investigator() as investigator:
        report = await investigator.start(investigation_id, ALERT)

    assert isinstance(report.outcome, LikelyCause)
    assert report.outcome.cause == PROVIDER_OUTAGE
    assert report.outcome.confidence is Confidence.HIGH
    assert [finding.worker for finding in report.outcome.supporting_findings] == [
        Worker.LOGS,
        Worker.PROVIDER_STATUS,
    ]
    assert [finding.worker for finding in report.other_findings] == [Worker.METRICS, Worker.DEPLOYS]
    assert await read_report(investigation_id) == report


async def test_the_synthesizer_runs_once_after_all_workers(open_investigator, ollama):
    _answer_with_an_outage(ollama)

    async with open_investigator() as investigator:
        await investigator.start(uuid4(), ALERT)

    (synthesizer_body,) = _bodies_asking_for(ollama, "cause")
    (judge_body,) = _bodies_asking_for(ollama, "cause_supported")
    assert ollama.bodies[-2:] == [synthesizer_body, judge_body]
    findings = synthesizer_body["messages"][1]["content"]
    for worker in Worker:
        assert f"from the {worker} worker: Found by {worker}" in findings


async def test_the_judge_is_not_asked_without_need(open_investigator, ollama):
    _answer_with_an_outage(ollama, cause="bad_deploy of payments", labels=["F1"])

    async with open_investigator() as investigator:
        report = await investigator.start(uuid4(), ALERT)

    assert report.outcome.reason is InconclusiveReason.NOT_BACKED_BY_NEEDED_SOURCE
    assert len(report.other_findings) == 4
    assert _bodies_asking_for(ollama, "cause_supported") == []


async def test_each_worker_gets_its_own_question(open_investigator, ollama):
    async with open_investigator() as investigator:
        await investigator.start(uuid4(), ALERT)

    asked = {
        body["messages"][1]["content"].rsplit("Question: ")[-1]: body["messages"][0]["content"]
        for body in ollama.bodies
    }
    assert "You check the request metrics" in asked["What do the metrics show?"]
    assert "You check the provider's status page" in asked["What does the provider say?"]


async def test_the_workers_run_at_the_same_time(open_investigator, source_tools):
    all_four_wait = asyncio.Barrier(4)
    seen_workers = set()

    async def answer(tool, _arguments):
        worker = WORKER_OF_TOOL[tool]
        if worker not in seen_workers:
            seen_workers.add(worker)
            async with asyncio.timeout(10):
                await all_four_wait.wait()
        return ANSWER

    source_tools.answer = answer
    async with open_investigator() as investigator:
        report = await investigator.start(uuid4(), ALERT)

    assert seen_workers == set(Worker)
    assert report.gaps == []


async def test_the_alert_is_cleaned_before_it_is_saved(
    open_investigator, ollama, connection_string
):
    alert = Alert(
        name="Checkout password=hunter2",
        service="check\u200bout",
        summary="orders\nfail " + "x" * 2000,
        started_at=ALERT.started_at,
    )
    async with open_investigator() as investigator:
        await investigator.start(uuid4(), alert)

    prompts = json.dumps(ollama.bodies, ensure_ascii=False).encode()
    for text in (prompts, await _saved_bytes(connection_string)):
        assert b"Checkout password=[secret removed]" in text
        assert b"orders fail xxx" in text
        for original in ("hunter2", "\u200b", "x" * 500):
            assert original.encode() not in text


@pytest.mark.parametrize("failing_worker", Worker)
async def test_one_failed_worker_keeps_the_others(open_investigator, source_tools, failing_worker):
    def answer(tool, _arguments):
        if WORKER_OF_TOOL[tool] is failing_worker:
            message = "broken"
            raise RuntimeError(message)
        return ANSWER

    source_tools.answer = answer
    async with open_investigator() as investigator:
        report = await investigator.start(uuid4(), ALERT)

    (gap,) = report.gaps
    assert (gap.worker, gap.kind) == (failing_worker, GapKind.ANALYSIS_FAILED)
    assert set(report.workers_without_problems) == set(Worker) - {failing_worker}


async def test_source_tools_down_ends_normally(open_investigator, source_tools):
    source_tools.answer = lambda *_: _raise(ToolFailedError("source-tools could not be reached"))

    async with open_investigator() as investigator:
        report = await investigator.start(uuid4(), ALERT)

    assert report.outcome == Inconclusive(reason=InconclusiveReason.NO_FINDINGS)
    assert {gap.worker for gap in report.gaps} == set(Worker)
    assert report.other_findings == []


async def test_model_down_after_planning_ends_normally(open_investigator, ollama):
    def refuse(_body):
        message = "refused"
        raise httpx.ConnectError(message)

    ollama.answer_each_step(searches=refuse, findings=refuse)

    async with open_investigator() as investigator:
        report = await investigator.start(uuid4(), ALERT)

    assert report.outcome == Inconclusive(reason=InconclusiveReason.NO_FINDINGS)
    assert {gap.worker for gap in report.gaps} == set(Worker)
    assert report.other_findings == []


async def test_no_original_error_is_saved_when_the_planner_fails(
    open_investigator, ollama, connection_string
):
    ollama.answer = lambda _body: _raise(RuntimeError("password=hunter2"))

    async with open_investigator() as investigator:
        with pytest.raises(PlanningFailedError):
            await investigator.start(uuid4(), ALERT)

    saved = await _saved_bytes(connection_string)
    assert b"PlanningFailedError" in saved
    assert b"hunter2" not in saved


async def test_no_original_error_is_saved_when_a_worker_fails(
    open_investigator, source_tools, connection_string
):
    source_tools.answer = lambda *_: _raise(RuntimeError("password=hunter2"))

    async with open_investigator() as investigator:
        await investigator.start(uuid4(), ALERT)

    saved = await _saved_bytes(connection_string)
    assert b"worker failed before it could finish" in saved
    assert b"hunter2" not in saved


def _fail_with_a_password(*_):
    message = "password=hunter2"
    raise RuntimeError(message)


@pytest.mark.parametrize(
    ("step", "reason"),
    [
        ("draft", InconclusiveReason.SYNTHESIZER_FAILED),
        ("verdict", InconclusiveReason.JUDGE_FAILED),
    ],
)
async def test_no_original_error_is_saved_when_the_conclusion_fails(
    open_investigator, ollama, connection_string, step, reason
):
    _answer_with_an_outage(ollama, **{step: _fail_with_a_password})

    async with open_investigator() as investigator:
        report = await investigator.start(uuid4(), ALERT)

    assert report.outcome.reason is reason
    assert len(report.other_findings) == 4
    saved = await _saved_bytes(connection_string)
    assert reason.encode() in saved
    assert b"hunter2" not in saved


async def test_no_original_error_is_saved_or_logged_when_the_report_fails(
    open_investigator, ollama, connection_string, monkeypatch, capsys
):
    configure_logging(sys.stdout)
    _answer_with_an_outage(ollama)
    monkeypatch.setattr(investigator_module, "save_or_return_first_report", _fail_with_a_password)

    async with open_investigator() as investigator:
        with pytest.raises(ReportFailedError) as caught:
            await investigator.start(uuid4(), ALERT)

    assert str(caught.value) == "The report could not be written or saved"
    assert caught.value.__cause__ is None
    saved = await _saved_bytes(connection_string)
    assert b"ReportFailedError" in saved
    assert b"hunter2" not in saved
    output = capsys.readouterr().out
    assert "RuntimeError" in output
    assert "hunter2" not in output


async def test_a_run_stopped_after_saving_can_be_resumed(
    open_investigator, ollama, sessions, read_report, monkeypatch
):
    _answer_with_an_outage(ollama)
    investigation_id = uuid4()
    is_saved = asyncio.Event()

    async def save_and_wait(*arguments):
        await save_or_return_first_report(*arguments)
        is_saved.set()
        await asyncio.sleep(60)

    with monkeypatch.context() as patch:
        patch.setattr(investigator_module, "save_or_return_first_report", save_and_wait)
        async with open_investigator() as investigator:
            running = asyncio.create_task(investigator.start(investigation_id, ALERT))
            async with asyncio.timeout(10):
                await is_saved.wait()
            running.cancel()
            with pytest.raises(asyncio.CancelledError):
                await running
    first_report = await read_report(investigation_id)

    async with open_investigator() as investigator:
        assert await investigator.resume(investigation_id) == first_report

    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(SavedReport)) == 1


async def test_each_report_is_logged_once(open_investigator, ollama, capsys):
    configure_logging(sys.stdout)
    _answer_with_an_outage(ollama)
    async with open_investigator() as investigator:
        await investigator.start(uuid4(), ALERT)
        likely_cause_output = capsys.readouterr().out
        ollama.answer_each_step()
        await investigator.start(uuid4(), ALERT)
        inconclusive_output = capsys.readouterr().out

    assert _logged_report(likely_cause_output) == {
        "outcome": "likely_cause",
        "category": "provider_outage",
        "component": "provider",
        "confidence": "high",
        "reason": None,
        "findings": 4,
        "gaps": 0,
    }
    assert _logged_report(inconclusive_output) == {
        "outcome": "inconclusive",
        "category": None,
        "component": None,
        "confidence": None,
        "reason": "no_findings",
        "findings": 0,
        "gaps": 0,
    }
    for private in ("Found by", "did not respond", "It is down"):
        assert private not in likely_cause_output


def _logged_report(output):
    entries = [json.loads(line) for line in output.splitlines()]
    (entry,) = [entry for entry in entries if entry["event"] == "report saved"]
    names = ("outcome", "category", "component", "confidence", "reason", "findings", "gaps")
    return {name: entry[name] for name in names}


async def test_a_failed_planner_fails_the_run(open_investigator, source_tools, ollama):
    ollama.answer_each_step(plan="not JSON")

    async with open_investigator() as investigator:
        with pytest.raises(PlanningFailedError):
            await investigator.start(uuid4(), ALERT)

    assert source_tools.calls == []


async def test_resuming_repeats_only_the_unfinished_worker(
    open_investigator, source_tools, connection_string
):
    investigation_id = uuid4()

    async def answer(tool, _arguments):
        if tool == "list_deploys":
            await asyncio.sleep(60)
        return ANSWER

    source_tools.answer = answer
    async with open_investigator() as investigator:
        running = asyncio.create_task(investigator.start(investigation_id, ALERT))
        await _wait_for_saved_results(connection_string, 3)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
    unfinished_calls = [call for call in source_tools.calls if call[0] == "list_deploys"]
    source_tools.calls.clear()
    source_tools.answer = lambda *_: ANSWER

    async with open_investigator() as investigator:
        report = await investigator.resume(investigation_id)

    assert source_tools.calls == unfinished_calls
    assert len(unfinished_calls) == 1
    assert report.workers_without_problems == list(Worker)


async def test_resuming_a_finished_run_changes_nothing(open_investigator, source_tools, ollama):
    investigation_id = uuid4()
    async with open_investigator() as investigator:
        first_report = await investigator.start(investigation_id, ALERT)
    source_tools.calls.clear()
    ollama.bodies.clear()

    async with open_investigator() as investigator:
        assert await investigator.resume(investigation_id) == first_report

    assert (source_tools.calls, ollama.bodies) == ([], [])


async def test_a_second_investigation_waits_for_the_first(open_investigator, source_tools, ollama):
    first_is_investigating = asyncio.Event()
    first_may_go_on = asyncio.Event()

    async def answer(_tool, _arguments):
        first_is_investigating.set()
        await first_may_go_on.wait()
        return ANSWER

    source_tools.answer = answer
    async with (
        open_investigator() as first,
        open_investigator() as second,
        asyncio.timeout(20),
        asyncio.TaskGroup() as runs,
    ):
        runs.create_task(first.start(uuid4(), ALERT))
        await first_is_investigating.wait()
        # Time for the other workers of the first to ask as well.
        await asyncio.sleep(0.3)
        calls_of_the_first = (len(ollama.bodies), len(source_tools.calls))
        second_run = runs.create_task(second.start(uuid4(), ALERT))
        # Time in which the second one could start.
        await asyncio.sleep(0.3)
        assert (len(ollama.bodies), len(source_tools.calls)) == calls_of_the_first
        assert not second_run.done()
        first_may_go_on.set()

    assert second_run.result().workers_without_problems == list(Worker)


async def test_a_failed_investigation_lets_the_next_one_start(open_investigator, ollama):
    async with open_investigator() as first, open_investigator() as second, asyncio.timeout(20):
        ollama.answer_each_step(plan="not JSON")
        with pytest.raises(PlanningFailedError):
            await first.start(uuid4(), ALERT)
        ollama.answer_each_step()
        report = await second.start(uuid4(), ALERT)

    assert report.workers_without_problems == list(Worker)


async def test_waiting_does_not_shorten_the_period(
    open_investigator, source_tools, connection_string
):
    started_a_minute_ago = ALERT.model_copy(
        update={"started_at": datetime.now(UTC) - timedelta(minutes=1)}
    )
    second_id = uuid4()
    first_is_investigating = asyncio.Event()
    first_may_go_on = asyncio.Event()

    async def answer(_tool, _arguments):
        first_is_investigating.set()
        await first_may_go_on.wait()
        return ANSWER

    source_tools.answer = answer
    async with (
        open_investigator() as first,
        open_investigator() as second,
        asyncio.timeout(20),
        asyncio.TaskGroup() as runs,
    ):
        runs.create_task(first.start(uuid4(), started_a_minute_ago))
        await first_is_investigating.wait()
        runs.create_task(second.start(second_id, started_a_minute_ago))
        await asyncio.sleep(0.3)
        first_still_ran_at = datetime.now(UTC)
        first_may_go_on.set()

    async with open_checkpointer(connection_string) as checkpointer:
        saved = await checkpointer.aget_tuple({"configurable": {"thread_id": str(second_id)}})
    assert saved is not None
    assert saved.checkpoint["channel_values"]["incident_period"].end > first_still_ran_at


async def test_an_unknown_investigation_cannot_be_resumed(open_investigator):
    async with open_investigator() as investigator:
        with pytest.raises(InvalidStateError):
            await investigator.resume(uuid4())


async def test_an_investigation_cannot_be_started_twice(open_investigator):
    investigation_id = uuid4()
    async with open_investigator() as investigator:
        first_report = await investigator.start(investigation_id, ALERT)
        with pytest.raises(InvestigationExistsError):
            await investigator.start(investigation_id, ALERT)

        assert await investigator.resume(investigation_id) == first_report


async def test_a_type_that_is_not_allowed_stops_the_resume(open_investigator, connection_string):
    investigation_id = uuid4()
    async with open_investigator() as investigator:
        await investigator.start(investigation_id, ALERT)
    types_without_result = [allowed for allowed in STATE_TYPES if allowed is not WorkerResult]
    strict_checkpointer = AsyncPostgresSaver.from_conn_string(
        connection_string, serde=JsonPlusSerializer(allowed_msgpack_modules=types_without_result)
    )

    async with open_investigator(strict_checkpointer) as investigator:
        with pytest.raises(InvalidStateError):
            await investigator.resume(investigation_id)


async def test_a_lost_database_fails_the_run(open_investigator, source_tools, connection_string):
    async with open_checkpointer(connection_string) as checkpointer:

        @asynccontextmanager
        async def same_checkpointer():
            yield checkpointer

        assert isinstance(checkpointer.conn, psycopg.AsyncConnection)
        backend_pid = checkpointer.conn.info.backend_pid

        async def answer(_tool, _arguments):
            # Ended by the server. Closing our side while a step uses it can wait forever.
            async with await psycopg.AsyncConnection.connect(connection_string) as connection:
                await connection.execute("SELECT pg_terminate_backend(%s)", [backend_pid])
            return ANSWER

        source_tools.answer = answer
        async with open_investigator(same_checkpointer()) as investigator:
            with pytest.raises(psycopg.OperationalError):
                await investigator.start(uuid4(), ALERT)


async def test_every_log_entry_names_its_investigation_and_step(open_investigator, capsys):
    configure_logging(sys.stdout)
    investigation_ids = [uuid4(), uuid4()]

    async with open_investigator() as investigator:
        await asyncio.gather(
            *[investigator.start(investigation_id, ALERT) for investigation_id in investigation_ids]
        )

    entries = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    for investigation_id in investigation_ids:
        own_entries = [
            entry for entry in entries if entry["investigation_id"] == str(investigation_id)
        ]
        assert sorted(
            entry["step"] for entry in own_entries if entry["event"] == "worker finished"
        ) == sorted(Worker)
        assert [
            entry["step"] for entry in own_entries if entry["event"] == "model call finished"
        ].count("planner") == 1
    assert all("step" in entry for entry in entries)
