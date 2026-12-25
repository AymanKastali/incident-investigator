import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from functools import partial
from importlib.metadata import version
from uuid import UUID, uuid4

import httpx2
import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from typer.testing import CliRunner

from incident_investigator import cli, http_service
from incident_investigator.cli import app
from incident_investigator.investigation.checkpoints import open_checkpointer
from incident_investigator.investigation.investigator import Investigator
from incident_investigator.investigation.report_storage import save_or_return_first_report
from incident_investigator.investigation.report_text import format_report
from incident_investigator.investigation.state import (
    Alert,
    Inconclusive,
    InconclusiveReason,
    Report,
)
from incident_investigator.investigation.workers import Dependencies
from incident_investigator.webhook import service
from incident_investigator.webhook.alert_storage import AlertInvestigation, InvestigationStatus
from incident_investigator.webhook.app import create_app
from incident_investigator.webhook.background_run import run_waiting_investigations

OPTIONS = {
    "--alert": "OrdersFailing",
    "--service": "checkout",
    "--summary": "83% of orders are failing",
    "--started-at": "2026-12-24T06:15:00Z",
}
ENVIRONMENT = {
    "SOURCE_TOOLS_TOKEN": "token",
    "SOURCE_TOOLS_URL": "http://source-tools:8000/mcp",
    "OLLAMA_URL": "http://ollama:11434",
    "OLLAMA_MODEL": "fake",
}
NO_REPORT = "There is no report, because the investigation failed.\n"


def test_version_option_prints_the_installed_version():
    result = CliRunner().invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.stdout.strip() == version("incident-investigator")


@pytest.mark.parametrize("token", [None, ""])
def test_source_tools_needs_a_token(token):
    environment = {
        "SOURCE_TOOLS_TOKEN": token,
        "LOKI_URL": "http://loki:3100",
        "PROMETHEUS_URL": "http://prometheus:9090",
        "PROVIDER_URL": "http://provider:8000",
    }

    result = CliRunner().invoke(app, ["source-tools"], env=environment)

    assert result.exit_code == 2
    assert "SOURCE_TOOLS_TOKEN" in result.stderr


def _investigate(options=None, environment=None):
    arguments = [part for option in (options or OPTIONS).items() for part in option]
    return CliRunner().invoke(
        app, ["investigate", *arguments], env={**ENVIRONMENT, **(environment or {})}
    )


@pytest.fixture
def _fake_connections(monkeypatch, source_tools, ollama, migrated_database_url, connection_string):
    """Give the command an investigator that uses the fakes and a real database."""
    ollama.answer_each_step()

    @asynccontextmanager
    async def open_investigator(_connections):
        # Created here, because an engine belongs to one event loop.
        engine = create_async_engine(migrated_database_url)
        try:
            async with open_checkpointer(connection_string) as checkpointer:
                sessions = async_sessionmaker(engine)
                dependencies = Dependencies(source_tools, sessions, ollama.language_model())
                yield Investigator(dependencies, checkpointer)
        finally:
            await engine.dispose()

    monkeypatch.setattr(cli, "_open_investigator", open_investigator)


@pytest.fixture
def _no_connections(monkeypatch):
    def refuse(_connections):
        pytest.fail("the investigation was started")

    monkeypatch.setattr(cli, "_open_investigator", refuse)


def _stored_report(connection_string):
    with psycopg.connect(connection_string) as connection:
        ((content,),) = connection.execute("SELECT content FROM report").fetchall()
    return Report.model_validate(content)


@pytest.mark.usefixtures("_fake_connections")
def test_prints_only_the_report(connection_string):
    result = _investigate()

    report = _stored_report(connection_string)
    assert result.exit_code == 0
    assert result.stdout == format_report(report) + "\n"
    entries = [json.loads(line) for line in result.stderr.splitlines()]
    assert entries[0]["event"] == "investigation started"
    assert UUID(entries[0]["investigation_id"]) == report.investigation_id
    assert report.alert.started_at == datetime(2026, 12, 24, 6, 15, tzinfo=UTC)


@pytest.mark.usefixtures("_fake_connections")
def test_an_inconclusive_report_is_a_success():
    result = _investigate()

    assert result.exit_code == 0
    assert result.stdout.startswith("Inconclusive: ")


@pytest.mark.usefixtures("_fake_connections")
def test_a_failed_planner_gives_no_report(ollama):
    ollama.answer_each_step(plan="not JSON")

    result = _investigate()

    assert (result.exit_code, result.stdout) == (1, "")
    assert result.stderr.endswith(NO_REPORT)
    assert "PlanningFailedError" in result.stderr


def test_a_database_that_is_down_gives_no_report():
    result = _investigate(
        environment={"PGHOST": "127.0.0.1", "PGPORT": "1", "PGPASSWORD": "hunter2"}
    )

    assert (result.exit_code, result.stdout) == (1, "")
    assert result.stderr.endswith(NO_REPORT)
    assert "OperationalError" in result.stderr
    assert "hunter2" not in result.stderr
    assert "127.0.0.1" not in result.stderr


@pytest.mark.usefixtures("_no_connections")
@pytest.mark.parametrize("value", [None, "", " "], ids=["missing", "empty", "blank"])
@pytest.mark.parametrize("option", ["--alert", "--service", "--summary"])
def test_needs_each_option(option, value):
    options = {name: given for name, given in OPTIONS.items() if name != option}
    if value is not None:
        options[option] = value

    result = _investigate(options)

    assert result.exit_code == 2
    assert option in result.stderr


@pytest.mark.usefixtures("_no_connections")
@pytest.mark.parametrize("token", [None, ""], ids=["missing", "empty"])
def test_investigate_needs_a_token(token):
    result = _investigate(environment={"SOURCE_TOOLS_TOKEN": token})

    assert result.exit_code == 2
    assert "--source-tools-token" in result.stderr


def _in_one_minute():
    return (datetime.now(UTC) + timedelta(minutes=1)).isoformat()


@pytest.mark.usefixtures("_no_connections")
@pytest.mark.parametrize(
    "started_at", ["2026-12-24T08:52:52", "2026-12-24", "yesterday", _in_one_minute]
)
def test_refuses_a_start_time(started_at):
    value = started_at() if callable(started_at) else started_at

    result = _investigate({**OPTIONS, "--started-at": value})

    assert result.exit_code == 2
    assert "--started-at" in result.stderr


@pytest.mark.usefixtures("_fake_connections")
def test_the_start_time_defaults_to_now(connection_string):
    options = {name: value for name, value in OPTIONS.items() if name != "--started-at"}

    assert _investigate(options).exit_code == 0

    started_at = _stored_report(connection_string).alert.started_at
    assert abs(datetime.now(UTC) - started_at) < timedelta(seconds=5)


@pytest.fixture
def _database_in_environment(monkeypatch, connection_string):
    """Name the migrated database in the PG* variables, as compose.yaml does."""
    names = {"host": "PGHOST", "port": "PGPORT", "user": "PGUSER", "dbname": "PGDATABASE"}
    settings = conninfo_to_dict(connection_string)
    for name, variable in {**names, "password": "PGPASSWORD"}.items():
        monkeypatch.setenv(variable, str(settings[name]))


@pytest.fixture
def add_investigation(sessions):
    async def add(status):
        investigation_id = uuid4()
        async with sessions() as session, session.begin():
            session.add(AlertInvestigation(id=investigation_id, status=status))
        return investigation_id

    return add


@pytest.fixture
def add_finished(sessions, add_investigation):
    """Add a finished investigation with a report, and return the report."""

    async def add():
        report = Report(
            investigation_id=await add_investigation(InvestigationStatus.FINISHED),
            alert=Alert(
                name="OrdersFailing",
                service="checkout",
                summary="Orders fail.",
                started_at=datetime(2026, 12, 24, 6, 15, tzinfo=UTC),
            ),
            outcome=Inconclusive(reason=InconclusiveReason.NO_FINDINGS),
            other_findings=[],
            gaps=[],
            workers_without_problems=[],
        )
        return await save_or_return_first_report(sessions, report)

    return add


async def _latest_report():
    # In a thread, because the command starts an event loop of its own.
    return await asyncio.to_thread(CliRunner().invoke, app, ["latest-report"])


@pytest.mark.anyio
@pytest.mark.usefixtures("_database_in_environment")
async def test_latest_report_prints_the_newest_report(add_finished):
    await add_finished()
    newest = await add_finished()

    result = await _latest_report()

    assert (result.exit_code, result.stdout) == (0, format_report(newest) + "\n")


@pytest.mark.anyio
@pytest.mark.usefixtures("_database_in_environment")
@pytest.mark.parametrize(
    ("status", "sentence"),
    [
        (InvestigationStatus.WAITING, "Investigation {} has not started yet."),
        (InvestigationStatus.RUNNING, "Investigation {} is still running."),
        (
            InvestigationStatus.FAILED,
            "Investigation {} failed, so there is no report. The log has the reason.",
        ),
    ],
)
async def test_latest_report_never_shows_an_older_one(
    add_finished, add_investigation, status, sentence
):
    await add_finished()
    newest_id = await add_investigation(status)

    result = await _latest_report()

    assert (result.exit_code, result.stdout) == (1, "")
    assert result.stderr == sentence.format(newest_id) + "\n"


@pytest.mark.usefixtures("_database_in_environment")
def test_latest_report_without_any_alert():
    result = CliRunner().invoke(app, ["latest-report"])

    assert (result.exit_code, result.stdout) == (1, "")
    assert result.stderr == "No alert has been received yet.\n"


def test_latest_report_with_a_database_that_is_down():
    result = CliRunner().invoke(
        app, ["latest-report"], env={"PGHOST": "127.0.0.1", "PGPORT": "1", "PGPASSWORD": "hunter2"}
    )

    assert (result.exit_code, result.stdout) == (1, "")
    assert result.stderr == "The report could not be read: OperationalError.\n"


def _serve(environment=None):
    return CliRunner().invoke(
        app, ["serve"], env={**ENVIRONMENT, "WEBHOOK_TOKEN": "token", **(environment or {})}
    )


@pytest.mark.parametrize("token", [None, ""], ids=["missing", "empty"])
@pytest.mark.parametrize(
    ("variable", "option"),
    [("WEBHOOK_TOKEN", "--webhook-token"), ("SOURCE_TOOLS_TOKEN", "--source-tools-token")],
)
def test_serve_needs_each_token(variable, option, token):
    result = _serve({variable: token})

    assert result.exit_code == 2
    assert option in result.stderr


def test_source_tools_refuses_an_empty_token():
    result = CliRunner().invoke(
        app,
        ["source-tools"],
        env={
            "SOURCE_TOOLS_TOKEN": "",
            "LOKI_URL": "http://loki",
            "PROMETHEUS_URL": "http://prometheus",
            "PROVIDER_URL": "http://provider",
        },
    )

    assert result.exit_code == 2
    assert "--token" in result.stderr


def test_serve_ends_when_the_background_run_fails(monkeypatch):
    async def fail(*_):
        message = "secret detail"
        raise RuntimeError(message)

    monkeypatch.setattr(service, "run_waiting_investigations", fail)
    # Zero means any free port.
    monkeypatch.setattr(http_service, "HTTP_PORT", 0)

    result = _serve()

    assert result.exit_code == 1
    last_entry = json.loads(result.stdout.splitlines()[-1])
    assert (last_entry["event"], last_entry["error"]) == ("service failed", "RuntimeError")
    assert "secret detail" not in result.output


def _webhook_client(sessions, investigation_stored):
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(create_app(sessions, "token", investigation_stored)),
        base_url="http://investigator:8000",
        headers={"Authorization": "Bearer token"},
    )


@pytest.mark.anyio
@pytest.mark.usefixtures("_fake_connections")
async def test_a_notification_ends_in_a_report(sessions, notification, read_all, read_report):
    investigation_stored = asyncio.Event()
    settings = cli._ServiceSettings("token", "http://source-tools", "http://ollama", "fake")  # noqa: SLF001
    background_run = asyncio.create_task(
        run_waiting_investigations(
            sessions,
            partial(cli._investigate, settings),  # noqa: SLF001
            investigation_stored,
        )
    )
    async with _webhook_client(sessions, investigation_stored) as http, asyncio.timeout(20):
        response = await http.post("/alerts", json=notification)
        while [row.status for row in await read_all(AlertInvestigation)] != ["finished"]:  # noqa: ASYNC110
            await asyncio.sleep(0.02)
    background_run.cancel()
    await asyncio.wait([background_run])

    assert response.status_code == 202
    (investigation,) = await read_all(AlertInvestigation)
    assert (await read_report(investigation.id)).alert.name == "OrdersFailing"


@pytest.mark.anyio
@pytest.mark.usefixtures("_database_in_environment")
async def test_a_restarted_database_does_not_lose_a_notification(connection_string, notification):
    async with (
        cli._open_sessions() as sessions,  # noqa: SLF001
        _webhook_client(sessions, asyncio.Event()) as http,
    ):
        assert (await http.post("/alerts", json=notification)).status_code == 202
        async with await psycopg.AsyncConnection.connect(connection_string) as connection:
            await connection.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                " WHERE datname = current_database() AND pid <> pg_backend_pid()"
            )

        assert (await http.post("/alerts", json=notification)).status_code == 202
