"""Command line of the incident investigator."""

import asyncio
from importlib.metadata import version
from typing import Annotated

import httpx2
import typer
import uvicorn

from incident_investigator import database
from incident_investigator.json_logging import configure_logging
from incident_investigator.source_tools.app import HTTP_PORT, Sources, create_app

SHUTDOWN_TIMEOUT_SECONDS = 5

# Empty, so psycopg reads the standard PG* environment variables.
DEPLOYS_CONNECTION_FROM_ENVIRONMENT = ""

app = typer.Typer(no_args_is_help=True)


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
        sources = Sources(loki, prometheus, provider, DEPLOYS_CONNECTION_FROM_ENVIRONMENT)
        server_config = uvicorn.Config(
            create_app(sources, token),
            host="0.0.0.0",  # noqa: S104 - reachable from the other containers; no port is published
            port=HTTP_PORT,
            log_config=None,
            access_log=False,
            timeout_graceful_shutdown=SHUTDOWN_TIMEOUT_SECONDS,
        )
        await uvicorn.Server(server_config).serve()
