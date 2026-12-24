import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from importlib.metadata import version
from uuid import UUID

import psycopg
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from typer.testing import CliRunner

from incident_investigator import cli
from incident_investigator.cli import app
from incident_investigator.investigation.checkpoints import open_checkpointer
from incident_investigator.investigation.investigator import Investigator
from incident_investigator.investigation.report_text import format_report
from incident_investigator.investigation.state import Report
from incident_investigator.investigation.workers import Dependencies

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
        async with open_checkpointer(connection_string) as checkpointer:
            sessions = async_sessionmaker(engine)
            dependencies = Dependencies(source_tools, sessions, ollama.language_model())
            yield Investigator(dependencies, checkpointer)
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
