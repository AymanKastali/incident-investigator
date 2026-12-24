"""Command line of the incident investigator."""

import asyncio
import sys
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import version
from typing import TYPE_CHECKING, Annotated
from uuid import uuid4

import httpx2
import structlog
import typer
import uvicorn
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from structlog.contextvars import bound_contextvars

from incident_investigator import database
from incident_investigator.investigation.checkpoints import open_checkpointer
from incident_investigator.investigation.investigator import Investigator
from incident_investigator.investigation.language_model import LanguageModel, create_chat_model
from incident_investigator.investigation.report_text import to_text
from incident_investigator.investigation.source_client import SourceTools, create_http_client
from incident_investigator.investigation.state import Alert
from incident_investigator.investigation.workers import Dependencies
from incident_investigator.json_logging import configure_logging
from incident_investigator.source_tools.app import HTTP_PORT, Sources, create_app

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from uuid import UUID

    from incident_investigator.investigation.state import Report

SHUTDOWN_TIMEOUT_SECONDS = 5

# Empty, so psycopg reads the standard PG* environment variables.
CONNECTION_STRING_FROM_ENVIRONMENT = ""

app = typer.Typer(no_args_is_help=True)
logger = structlog.get_logger()


def _print_version(*, requested: bool) -> None:
    if not requested:
        return
    typer.echo(version("incident-investigator"))
    raise typer.Exit


@app.callback()
def main(
    *,
    _show_version: Annotated[
        bool,
        typer.Option(
            "--version", callback=_print_version, is_eager=True, help="Print the version and exit."
        ),
    ] = False,
) -> None:
    """Find the likely cause of an incident, backed by evidence."""


@app.command()
def migrate() -> None:
    """Create or update the investigator's tables."""
    database.migrate(database.DATABASE_URL_FROM_ENVIRONMENT)


@app.command()
def source_tools(
    token: Annotated[str, typer.Option(envvar="SOURCE_TOOLS_TOKEN", show_envvar=True)],
    loki_url: Annotated[str, typer.Option(envvar="LOKI_URL")],
    prometheus_url: Annotated[str, typer.Option(envvar="PROMETHEUS_URL")],
    provider_url: Annotated[str, typer.Option(envvar="PROVIDER_URL")],
) -> None:
    """Serve the read-only source tools over MCP."""
    configure_logging()
    asyncio.run(
        _serve_source_tools(
            token=token,
            loki_url=loki_url,
            prometheus_url=prometheus_url,
            provider_url=provider_url,
        )
    )


async def _serve_source_tools(
    *, token: str, loki_url: str, prometheus_url: str, provider_url: str
) -> None:
    async with (
        httpx2.AsyncClient(base_url=loki_url) as loki,
        httpx2.AsyncClient(base_url=prometheus_url) as prometheus,
        httpx2.AsyncClient(base_url=provider_url) as provider,
    ):
        sources = Sources(loki, prometheus, provider, CONNECTION_STRING_FROM_ENVIRONMENT)
        server_config = uvicorn.Config(
            create_app(sources, token),
            host="0.0.0.0",  # noqa: S104 - reachable from the other containers; no port is published
            port=HTTP_PORT,
            log_config=None,
            access_log=False,
            timeout_graceful_shutdown=SHUTDOWN_TIMEOUT_SECONDS,
        )
        await uvicorn.Server(server_config).serve()


def _refuse_blank(value: str) -> str:
    if not value.strip():
        message = "must not be empty"
        raise typer.BadParameter(message)
    return value


def _parse_past_time(value: str) -> datetime:
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        message = "must be a time such as 2026-12-24T08:52:52Z"
        raise typer.BadParameter(message) from None
    if moment.tzinfo is None:
        message = "must have a time zone, such as the Z in 2026-12-24T08:52:52Z"
        raise typer.BadParameter(message)
    if moment > datetime.now(UTC):
        message = "must not be in the future"
        raise typer.BadParameter(message)
    return moment


@app.command()
def investigate(  # noqa: PLR0913 - each parameter is an option of the command
    *,
    alert: Annotated[
        str, typer.Option(callback=_refuse_blank, help="The alert's name, such as OrdersFailing.")
    ],
    service: Annotated[
        str, typer.Option(callback=_refuse_blank, help="The service the alert is about.")
    ],
    summary: Annotated[
        str, typer.Option(callback=_refuse_blank, help="What the alert says, in one sentence.")
    ],
    source_tools_token: Annotated[
        str, typer.Option(envvar="SOURCE_TOOLS_TOKEN", callback=_refuse_blank)
    ],
    source_tools_url: Annotated[str, typer.Option(envvar="SOURCE_TOOLS_URL")],
    ollama_url: Annotated[str, typer.Option(envvar="OLLAMA_URL")],
    ollama_model: Annotated[str, typer.Option(envvar="OLLAMA_MODEL")],
    started_at: Annotated[
        datetime | None,
        typer.Option(
            parser=_parse_past_time,
            metavar="TIME",
            help="When the alert started, such as 2026-12-24T08:52:52Z. Now, if not given.",
        ),
    ] = None,
) -> None:
    """Investigate an alert and print the report. The log goes to standard error."""
    configure_logging(sys.stderr)
    received_alert = Alert(
        name=alert,
        service=service,
        summary=summary,
        started_at=started_at or datetime.now(UTC),
    )
    connections = _Connections(
        source_tools_token=source_tools_token,
        source_tools_url=source_tools_url,
        ollama_url=ollama_url,
        ollama_model=ollama_model,
    )
    investigation_id = uuid4()
    with bound_contextvars(investigation_id=str(investigation_id)):
        logger.info("investigation started")
        try:
            report = asyncio.run(_investigate(connections, investigation_id, received_alert))
        except Exception as error:  # noqa: BLE001 - every failure ends without a report
            # Only its type, because a connection error names the host.
            logger.error("investigation failed", error=type(error).__name__)  # noqa: TRY400
            typer.echo("There is no report, because the investigation failed.", err=True)
            raise typer.Exit(code=1) from None
    typer.echo(to_text(report))


@dataclass(frozen=True)
class _Connections:
    """Where an investigation reads and asks. The database comes from the environment."""

    source_tools_token: str
    source_tools_url: str
    ollama_url: str
    ollama_model: str


async def _investigate(connections: _Connections, investigation_id: UUID, alert: Alert) -> Report:
    async with _open_investigator(connections) as investigator:
        return await investigator.start(investigation_id, alert)


@asynccontextmanager
async def _open_investigator(connections: _Connections) -> AsyncGenerator[Investigator]:
    # Without parameters in its errors, because they are evidence.
    engine = create_async_engine(database.DATABASE_URL_FROM_ENVIRONMENT, hide_parameters=True)
    try:
        async with (
            create_http_client(connections.source_tools_token) as http,
            open_checkpointer(CONNECTION_STRING_FROM_ENVIRONMENT) as checkpointer,
        ):
            chat = create_chat_model(connections.ollama_url, connections.ollama_model)
            dependencies = Dependencies(
                source_tools=SourceTools(http, connections.source_tools_url),
                sessions=async_sessionmaker(engine),
                model=LanguageModel(chat),
            )
            yield Investigator(dependencies, checkpointer)
    finally:
        await engine.dispose()
