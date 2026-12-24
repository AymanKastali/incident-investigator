from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import NullPool, create_engine, inspect, text

from incident_investigator.database import migrate


@pytest.fixture
def connection(empty_database_url):
    with create_engine(empty_database_url, poolclass=NullPool).connect() as connection:
        yield connection


def _version(connection):
    return connection.scalar(text("SELECT version_num FROM alembic_version"))


def test_an_empty_database_reaches_the_latest_version(empty_database_url, connection):
    migrate(empty_database_url)

    assert inspect(connection).has_table("evidence")
    assert _version(connection) == "0001"


def test_a_second_run_changes_nothing(migrated_database_url, connection):
    connection.execute(
        text(
            "INSERT INTO evidence (investigation_id, tool, arguments, content)"
            " VALUES (:investigation_id, 'list_deploys', '{}', 'kept')"
        ),
        {"investigation_id": uuid4()},
    )
    connection.commit()

    migrate(migrated_database_url)

    assert connection.scalars(text("SELECT content FROM evidence")).all() == ["kept"]
    assert _version(connection) == "0001"


@pytest.mark.usefixtures("migrated_database_url")
def test_the_tables_match_the_python_definitions(connection):
    config = Config(attributes={"connection": connection})
    config.set_main_option("script_location", "incident_investigator:migrations")

    command.check(config)
