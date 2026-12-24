import pytest
from psycopg.conninfo import conninfo_to_dict
from typer.testing import CliRunner

from payment_demo.cli import app
from payment_demo.outage import Outage


@pytest.fixture
def outage(tmp_path, monkeypatch):
    marker = tmp_path / "started"
    monkeypatch.setenv("OUTAGE_MARKER", str(marker))
    return Outage(marker)


@pytest.fixture
def _database_settings(conninfo, monkeypatch):
    settings = conninfo_to_dict(conninfo)
    monkeypatch.setenv("PGHOST", settings["host"])
    monkeypatch.setenv("PGPORT", settings["port"])
    monkeypatch.setenv("PGUSER", settings["user"])
    monkeypatch.setenv("PGPASSWORD", settings["password"])
    monkeypatch.setenv("PGDATABASE", settings["dbname"])


def _run(*arguments):
    return CliRunner().invoke(app, arguments)


def _stored_deploys(database):
    return database.execute("SELECT service, version FROM deploys").fetchall()


def test_break_and_restore_the_provider(outage):
    assert _run("break-provider").exit_code == 0
    assert outage.started_at() is not None

    assert _run("restore-provider").exit_code == 0
    assert outage.started_at() is None


def test_breaking_twice_succeeds(outage):
    assert _run("break-provider").exit_code == 0
    first_start = outage.started_at()

    assert _run("break-provider").exit_code == 0
    assert outage.started_at() == first_start


def test_restoring_twice_succeeds(outage):
    assert _run("restore-provider").exit_code == 0
    assert _run("restore-provider").exit_code == 0
    assert outage.started_at() is None


@pytest.mark.usefixtures("_database_settings")
def test_records_a_deploy(database):
    assert _run("record-deploy", "payments", "1.4.2").exit_code == 0
    assert _stored_deploys(database) == [("payments", "1.4.2")]


@pytest.mark.usefixtures("_database_settings")
def test_refuses_an_unknown_service(database):
    assert _run("record-deploy", "provider", "1.4.2").exit_code == 2
    assert _stored_deploys(database) == []


@pytest.mark.usefixtures("_database_settings")
def test_refuses_a_blank_version(database):
    assert _run("record-deploy", "payments", "").exit_code == 2
    assert _stored_deploys(database) == []


def test_a_missing_setting_is_refused(monkeypatch):
    monkeypatch.delenv("OUTAGE_MARKER", raising=False)

    result = _run("break-provider")

    assert result.exit_code == 2
    assert "OUTAGE_MARKER" in result.output
