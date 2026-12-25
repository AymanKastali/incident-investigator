import copy
import inspect
import json
import logging
from datetime import UTC, datetime, timedelta
from functools import partial
from itertools import count
from pathlib import Path
from uuid import uuid4

import httpx
import httpx2
import psycopg
import pytest
import structlog
from langchain_ollama import ChatOllama
from psycopg import sql
from psycopg.conninfo import make_conninfo
from sqlalchemy import make_url, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from testcontainers.community.postgres import PostgresContainer
from testcontainers.core.container import DockerContainer
from testcontainers.core.wait_strategies import HttpWaitStrategy

from incident_investigator.database import migrate
from incident_investigator.investigation import report_storage
from incident_investigator.investigation.language_model import LanguageModel, create_chat_model
from incident_investigator.investigation.source_client import CheckedAnswer, SourceTools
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
    loggers = [logging.getLogger(name) for name in (None, "httpx", "httpx2", "mcp")]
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


@pytest.fixture
async def sessions(migrated_database_url):
    engine = create_async_engine(migrated_database_url)
    yield async_sessionmaker(engine)
    await engine.dispose()


@pytest.fixture
def read_all(sessions):
    """Read every row of a table."""

    async def read(table):
        async with sessions() as session:
            return (await session.scalars(select(table))).all()

    return read


@pytest.fixture
def read_report(sessions):
    """Read a stored report. Fails if the investigation has none."""

    return partial(report_storage.read_report, sessions)


@pytest.fixture
def connection_string(migrated_database_url):
    """The migrated database, in the form that psycopg reads."""
    url = make_url(migrated_database_url).set(drivername="postgresql")
    return url.render_as_string(hide_password=False)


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


# Sent by Alertmanager 0.35.1, with the alerts of a stopped payments service.
NOTIFICATION = {
    "receiver": "investigator",
    "status": "firing",
    "alerts": [
        {
            "status": "firing",
            "labels": {"alertname": "OrdersFailing", "service": "checkout", "severity": "critical"},
            "annotations": {"summary": "100% of orders are failing."},
            "startsAt": "2026-12-24T06:15:21.099123456Z",
            "endsAt": "0001-01-01T00:00:00Z",
            "generatorURL": "http://prometheus:9090/graph?g0.expr=up&g0.tab=1",
            "fingerprint": "5ef77f1f8a3ecb8d",
        },
        {
            "status": "firing",
            "labels": {
                "alertname": "ServiceDown",
                "instance": "payments:8000",
                "job": "payments",
                "service": "payments",
                "severity": "critical",
            },
            "annotations": {"summary": "Prometheus cannot read payments."},
            "startsAt": "2026-12-24T06:15:36.099123456Z",
            "endsAt": "0001-01-01T00:00:00Z",
            "generatorURL": "http://prometheus:9090/graph?g0.expr=up&g0.tab=1",
            "fingerprint": "0c1d9a7be2f34a56",
        },
    ],
    "notification_reason": "first notification",
    "groupLabels": {},
    "commonLabels": {"severity": "critical"},
    "commonAnnotations": {},
    "routeLabels": {},
    "externalURL": "http://alertmanager:9093",
    "version": "4",
    "groupKey": '{}/{service=~"checkout|payments"}:{}',
    "truncatedAlerts": 0,
}


@pytest.fixture
def notification():
    return copy.deepcopy(NOTIFICATION)


PLAN_ANSWER = json.dumps(
    {
        "possible_causes": [{"category": "provider_outage", "component": "provider"}],
        "questions": {
            "logs": "What do the logs show?",
            "metrics": "What do the metrics show?",
            "deploys": "What was deployed?",
            "provider_status": "What does the provider say?",
        },
    }
)


INCONCLUSIVE_DRAFT = json.dumps(
    {"explanation": "Nothing explains it.", "cause": "inconclusive", "findings": []}
)
REFUSING_VERDICT = json.dumps({"findings": [], "reason": "No.", "cause_supported": False})


class FakeSourceTools(SourceTools):
    """The source tools. A test sets how they answer a tool and its arguments, and may wait."""

    def __init__(self):
        self.calls = []
        self.answer = lambda _tool, _arguments: CheckedAnswer("provider did not respond", [])

    async def call(self, tool, arguments):
        self.calls.append((tool, dict(arguments)))
        answer = self.answer(tool, arguments)
        return await answer if inspect.isawaitable(answer) else answer


@pytest.fixture
def source_tools():
    return FakeSourceTools()


class FakeOllama:
    """The model's server. A test sets how it answers the body of a request.

    An answer is the model's text, a whole response, or something to wait for that gives one.
    """

    def __init__(self):
        self.bodies = []
        self.answer = lambda _body: "{}"

    async def _respond(self, request):
        body = json.loads(request.content)
        self.bodies.append(body)
        answer = self.answer(body)
        if inspect.isawaitable(answer):
            answer = await answer
        return self.reply(answer) if isinstance(answer, str) else answer

    def answer_each_step(
        self,
        plan=PLAN_ANSWER,
        searches='{"searches": []}',
        findings='{"findings": []}',
        draft=INCONCLUSIVE_DRAFT,
        verdict=REFUSING_VERDICT,
    ):
        """Set one answer for each step of an investigation: text, or a function of the body."""

        def answer(body):
            asked_for = body["format"]["properties"]
            if "searches" in asked_for:
                step_answer = searches
            elif "cause" in asked_for:
                step_answer = draft
            elif "cause_supported" in asked_for:
                step_answer = verdict
            elif "findings" in asked_for:
                step_answer = findings
            else:
                step_answer = plan
            return step_answer(body) if callable(step_answer) else step_answer

        self.answer = answer

    def reply(self, text, done_reason="stop"):
        reply = {
            "model": "fake",
            "created_at": "2026-12-24T06:00:00Z",
            "message": {"role": "assistant", "content": text},
            "done": True,
            "done_reason": done_reason,
            "prompt_eval_count": 100,
            "eval_count": 20,
        }
        return httpx.Response(200, content=json.dumps(reply) + "\n")

    def language_model(self, **options):
        chat = create_chat_model("http://ollama:11434", "fake")
        settings = {name: getattr(chat, name) for name in chat.model_fields_set}
        transport = httpx.MockTransport(self._respond)
        fake_chat = ChatOllama(**settings, async_client_kwargs={"transport": transport})
        return LanguageModel(fake_chat, **options)


@pytest.fixture
def ollama():
    return FakeOllama()
