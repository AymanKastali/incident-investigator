import logging
from datetime import UTC, datetime, timedelta
from itertools import count
from pathlib import Path
from uuid import uuid4

import httpx2
import psycopg
import pytest
import structlog
from psycopg import sql
from psycopg.conninfo import make_conninfo
from sqlalchemy import make_url
from testcontainers.community.postgres import PostgresContainer
from testcontainers.core.container import DockerContainer
from testcontainers.core.wait_strategies import HttpWaitStrategy

from incident_investigator.database import migrate
from incident_investigator.source_tools.period import Period

# The same image as both databases in compose.yaml.
POSTGRES_IMAGE = (
    "postgres:18.7-trixie@sha256:5bf055c7e002b432aea71501b03b09c53097f68e4456a87529efb48637fae579"
)
# The image that the loki service in compose.yaml is built from.
LOKI_IMAGE = (
    "grafana/loki:3.7.11@sha256:4c86f2ad5003304c8da84d29da2279b04eb999d716f8089c88e4fa4a44b0781e"
)
LOKI_PORT = 3100
REPOSITORY = Path(__file__).parents[1]
DEMO = REPOSITORY / "demo"
READER_PASSWORD = "reader-password"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(autouse=True)
def _restore_logging():
    loggers = [logging.getLogger(name) for name in (None, "httpx2", "mcp")]
    levels = [logger.level for logger in loggers]
    root_logger = logging.getLogger()
    handlers = root_logger.handlers[:]
    yield
    root_logger.handlers = handlers
    for logger, level in zip(loggers, levels, strict=True):
        logger.setLevel(level)
    structlog.reset_defaults()


@pytest.fixture(scope="session")
def postgres_url():
    with PostgresContainer(POSTGRES_IMAGE, driver=None) as postgres:
        yield postgres.get_connection_url()


@pytest.fixture
def empty_database_url(postgres_url):
    name = f"test_{uuid4().hex}"
    with psycopg.connect(postgres_url, autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    url = make_url(postgres_url).set(drivername="postgresql+psycopg", database=name)
    return url.render_as_string(hide_password=False)


@pytest.fixture
def migrated_database_url(empty_database_url):
    migrate(empty_database_url)
    return empty_database_url


@pytest.fixture(scope="session")
def demo_database_url():
    postgres = (
        PostgresContainer(POSTGRES_IMAGE, dbname="demo", driver=None)
        .with_env("DEMO_READER_PASSWORD", READER_PASSWORD)
        # Numbered as in compose.yaml, because they run in alphabetical order.
        .with_volume_mapping(DEMO / "schema.sql", "/docker-entrypoint-initdb.d/1-schema.sql", "ro")
        .with_volume_mapping(DEMO / "reader.sql", "/docker-entrypoint-initdb.d/2-reader.sql", "ro")
    )
    with postgres:
        yield postgres.get_connection_url()


@pytest.fixture(scope="session")
def demo_reader_url(demo_database_url):
    return make_conninfo(demo_database_url, user="investigator_reader", password=READER_PASSWORD)


class LogMinutes:
    """Two minutes of the past that belong to one test, and the way to log lines in them."""

    def __init__(self, loki_url, start, test_name):
        self.period = Period(start, start + timedelta(minutes=2))
        self._loki_url = loki_url
        self._test_name = test_name

    def send(self, *lines, seconds=1):
        """Log the lines 1 ms apart, the first one this many seconds after the start."""
        first_at = int(self.period.start.timestamp()) * 10**9 + seconds * 10**9
        values = [[str(first_at + number * 10**6), line] for number, line in enumerate(lines)]
        # Its own stream, because Loki refuses lines much older than others of the same stream.
        labels = {"service": "payments", "test": self._test_name}
        response = httpx2.post(
            f"{self._loki_url}/loki/api/v1/push",
            json={"streams": [{"stream": labels, "values": values}]},
        )
        response.raise_for_status()


@pytest.fixture(scope="session")
def loki_url():
    loki = (
        DockerContainer(LOKI_IMAGE)
        .with_command("-config.file=/etc/loki/loki.yml")
        .with_volume_mapping(REPOSITORY / "monitoring" / "loki.yml", "/etc/loki/loki.yml", "ro")
        .with_exposed_ports(LOKI_PORT)
        .waiting_for(HttpWaitStrategy(LOKI_PORT, "/ready"))
    )
    with loki:
        yield f"http://{loki.get_container_host_ip()}:{loki.get_exposed_port(LOKI_PORT)}"


@pytest.fixture(scope="session")
def unused_log_starts():
    two_hours_ago = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=2)
    return (two_hours_ago + timedelta(minutes=2 * number) for number in count())


@pytest.fixture
def log_minutes(loki_url, unused_log_starts, request):
    return LogMinutes(loki_url, next(unused_log_starts), request.node.name)
