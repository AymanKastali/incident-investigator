import logging
from pathlib import Path

import psycopg
import pytest
import structlog
from testcontainers.community.postgres import PostgresContainer

# The same image as demo-postgres in compose.yaml.
POSTGRES_IMAGE = (
    "postgres:18.7-trixie@sha256:5bf055c7e002b432aea71501b03b09c53097f68e4456a87529efb48637fae579"
)
SCHEMA = Path(__file__).parents[1] / "schema.sql"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(autouse=True)
def _restore_logging():
    root_logger = logging.getLogger()
    handlers = root_logger.handlers[:]
    level = root_logger.level
    yield
    root_logger.handlers = handlers
    root_logger.setLevel(level)
    structlog.reset_defaults()


@pytest.fixture(params=[0, -1, 1.5, "5", 1_000_001])
def invalid_amount(request):
    return request.param


@pytest.fixture(scope="session")
def conninfo():
    postgres = PostgresContainer(POSTGRES_IMAGE, driver=None).with_volume_mapping(
        SCHEMA, "/docker-entrypoint-initdb.d/schema.sql", "ro"
    )
    with postgres:
        yield postgres.get_connection_url()


@pytest.fixture
def database(conninfo):
    with psycopg.connect(conninfo, autocommit=True) as connection:
        connection.execute("TRUNCATE orders, deploys")
        yield connection
