"""Command line of the incident investigator."""

import asyncio
import sys
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from importlib.metadata import version
from typing import TYPE_CHECKING, Annotated
from uuid import uuid4

import httpx2
import structlog
import typer
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from structlog.contextvars import bound_contextvars

from incident_investigator import database
from incident_investigator.http_service import create_server
from incident_investigator.investigation.checkpoints import open_checkpointer
from incident_investigator.investigation.investigator import Investigator
from incident_investigator.investigation.language_model import LanguageModel, create_chat_model
from incident_investigator.investigation.report_storage import read_report
from incident_investigator.investigation.report_text import format_report
from incident_investigator.investigation.source_client import SourceTools, create_http_client
from incident_investigator.investigation.state import Alert
from incident_investigator.investigation.workers import Dependencies
from incident_investigator.json_logging import configure_logging, log_error_type
from incident_investigator.source_tools.app import Sources
from incident_investigator.source_tools.app import create_app as create_source_tools_app
from incident_investigator.webhook.alert_storage import (
    InvestigationStatus,
    find_newest_investigation,
)
from incident_investigator.webhook.service import serve_webhook

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from uuid import UUID

    from incident_investigator.evidence import Sessions
    from incident_investigator.investigation.state import Report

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


def _refuse_blank(value: str) -> str:
    if not value.strip():
        message = "must not be empty"
        raise typer.BadParameter(message)
    return value


_SourceToolsToken = Annotated[
    str, typer.Option(envvar="SOURCE_TOOLS_TOKEN", callback=_refuse_blank)
]


@app.command()
def source_tools(
    token: Annotated[
        str, typer.Option("--token", envvar="SOURCE_TOOLS_TOKEN", callback=_refuse_blank)
    ],
    loki_url: Annotated[str, typer.Option(envvar="LOKI_URL")],
    prometheus_url: Annotated[str, typer.Option(envvar="PROMETHEUS_URL")],
    provider_url: Annotated[str, typer.Option(envvar="PROVIDER_URL")],
) -> None:
    """Serve the read-only source tools over MCP."""
    configure_logging(sys.stdout)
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
        sources = Sources(loki, prometheus, provider, database.CONNECTION_STRING_FROM_ENVIRONMENT)
        source_tools_app = create_source_tools_app(sources, token)
        await create_server(source_tools_app).serve()


# What else an investigation needs to reach, for each command that runs one.
_SourceToolsUrl = Annotated[str, typer.Option(envvar="SOURCE_TOOLS_URL")]
_OllamaUrl = Annotated[str, typer.Option(envvar="OLLAMA_URL")]
_OllamaModel = Annotated[str, typer.Option(envvar="OLLAMA_MODEL")]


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
    source_tools_token: _SourceToolsToken,
    source_tools_url: _SourceToolsUrl,
    ollama_url: _OllamaUrl,
    ollama_model: _OllamaModel,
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
    settings = _ServiceSettings(
        source_tools_token=source_tools_token,
        source_tools_url=source_tools_url,
        ollama_url=ollama_url,
        ollama_model=ollama_model,
    )
    investigation_id = uuid4()
    with bound_contextvars(investigation_id=str(investigation_id)):
        logger.info("investigation started")
        try:
            report = asyncio.run(_investigate(settings, investigation_id, received_alert))
        except Exception as error:  # noqa: BLE001 - every failure ends without a report
            log_error_type(logger, "investigation failed", error)
            typer.echo("There is no report, because the investigation failed.", err=True)
            raise typer.Exit(code=1) from None
    typer.echo(format_report(report))


@dataclass(frozen=True)
class _ServiceSettings:
    """How to reach the source tools and the model. The database comes from the environment."""

    source_tools_token: str
    source_tools_url: str
    ollama_url: str
    ollama_model: str


async def _investigate(settings: _ServiceSettings, investigation_id: UUID, alert: Alert) -> Report:
    async with _open_investigator(settings) as investigator:
        return await investigator.start(investigation_id, alert)


@asynccontextmanager
async def _open_investigator(settings: _ServiceSettings) -> AsyncGenerator[Investigator]:
    async with (
        _open_sessions() as sessions,
        create_http_client(settings.source_tools_token) as http,
        open_checkpointer(database.CONNECTION_STRING_FROM_ENVIRONMENT) as checkpointer,
    ):
        chat = create_chat_model(settings.ollama_url, settings.ollama_model)
        dependencies = Dependencies(
            source_tools=SourceTools(http, settings.source_tools_url),
            sessions=sessions,
            model=LanguageModel(chat),
        )
        yield Investigator(dependencies, checkpointer)


@asynccontextmanager
async def _open_sessions() -> AsyncGenerator[Sessions]:
    engine = create_async_engine(
        database.DATABASE_URL_FROM_ENVIRONMENT,
        # Without parameters in its errors, because they are evidence and alerts.
        hide_parameters=True,
        # Replaces a connection that a restart of the database has closed.
        pool_pre_ping=True,
    )
    try:
        yield async_sessionmaker(engine)
    finally:
        await engine.dispose()


@app.command()
def serve(
    webhook_token: Annotated[str, typer.Option(envvar="WEBHOOK_TOKEN", callback=_refuse_blank)],
    source_tools_token: _SourceToolsToken,
    source_tools_url: _SourceToolsUrl,
    ollama_url: _OllamaUrl,
    ollama_model: _OllamaModel,
) -> None:
    """Receive alerts from Alertmanager and investigate them, one after another."""
    configure_logging(sys.stdout)
    settings = _ServiceSettings(
        source_tools_token=source_tools_token,
        source_tools_url=source_tools_url,
        ollama_url=ollama_url,
        ollama_model=ollama_model,
    )
    try:
        asyncio.run(_serve_webhook(webhook_token, settings))
    except Exception as error:  # noqa: BLE001 - whatever it is, Docker must restart the service
        log_error_type(logger, "service failed", error)
        raise typer.Exit(code=1) from None


async def _serve_webhook(webhook_token: str, settings: _ServiceSettings) -> None:
    async with _open_sessions() as sessions:
        await serve_webhook(sessions, webhook_token, partial(_investigate, settings))


class _NoReportError(Exception):
    """There is no report about the newest alert. The message says why, for the engineer."""


_WHY_THERE_IS_NO_REPORT = {
    InvestigationStatus.WAITING: "Investigation {id} has not started yet.",
    InvestigationStatus.RUNNING: "Investigation {id} is still running.",
    InvestigationStatus.FAILED: (
        "Investigation {id} failed, so there is no report. The log has the reason."
    ),
}


@app.command()
def latest_report() -> None:
    """Print the report about the newest alert, or say why there is none."""
    try:
        report = asyncio.run(_read_latest_report())
    except _NoReportError as reason:
        typer.echo(str(reason), err=True)
        raise typer.Exit(code=1) from None
    except SQLAlchemyError as error:
        # Only its type, because a connection error names the host.
        typer.echo(f"The report could not be read: {type(error).__name__}.", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(format_report(report))


async def _read_latest_report() -> Report:
    """Raises _NoReportError rather than return an older report, which would mislead."""
    async with _open_sessions() as sessions:
        newest = await find_newest_investigation(sessions)
        if newest is None:
            message = "No alert has been received yet."
            raise _NoReportError(message)
        if newest.status is not InvestigationStatus.FINISHED:
            reason = _WHY_THERE_IS_NO_REPORT[newest.status].format(id=newest.id)
            raise _NoReportError(reason)
        return await read_report(sessions, newest.id)
