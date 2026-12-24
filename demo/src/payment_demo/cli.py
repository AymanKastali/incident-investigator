"""Command line of the demo: one command per service, plus the commands that change its state."""

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import httpx2
import psycopg
import typer
import uvicorn

from payment_demo import checkout as checkout_service
from payment_demo import deploys
from payment_demo import payments as payments_service
from payment_demo import provider as provider_service
from payment_demo.logs import configure_logging
from payment_demo.outage import Outage
from payment_demo.traffic import send_orders

if TYPE_CHECKING:
    from fastapi import FastAPI

# Each caller waits longer than the service it calls, so the failure closest to the cause is
# reported first.
PROVIDER_TIMEOUT_SECONDS = 2
PAYMENTS_TIMEOUT_SECONDS = 5
CHECKOUT_TIMEOUT_SECONDS = 10

# Must match the service URLs and the healthcheck in compose.yaml.
HTTP_PORT = 8000
SHUTDOWN_TIMEOUT_SECONDS = 5

# Empty, so psycopg reads the standard PG* environment variables.
DATABASE_FROM_ENVIRONMENT = ""

OutageMarker = Annotated[Path, typer.Option(envvar="OUTAGE_MARKER")]

app = typer.Typer(no_args_is_help=True)


@app.command()
def checkout(payments_url: Annotated[str, typer.Option(envvar="PAYMENTS_URL")]) -> None:
    """Run the checkout service."""
    payments_client = httpx2.AsyncClient(base_url=payments_url, timeout=PAYMENTS_TIMEOUT_SECONDS)
    api = checkout_service.create_app(DATABASE_FROM_ENVIRONMENT, payments_client)
    _serve("checkout", api)


@app.command()
def payments(provider_url: Annotated[str, typer.Option(envvar="PROVIDER_URL")]) -> None:
    """Run the payments service."""
    provider_client = httpx2.AsyncClient(base_url=provider_url, timeout=PROVIDER_TIMEOUT_SECONDS)
    _serve("payments", payments_service.create_app(provider_client))


@app.command()
def provider(outage_marker: OutageMarker) -> None:
    """Run the fake payment provider."""
    _serve("provider", provider_service.create_app(Outage(outage_marker)))


@app.command()
def traffic(
    checkout_url: Annotated[str, typer.Option(envvar="CHECKOUT_URL")],
    heartbeat_file: Annotated[Path, typer.Option(envvar="HEARTBEAT_FILE")],
) -> None:
    """Send orders to checkout until stopped."""
    configure_logging("traffic")
    asyncio.run(_send_orders_to(checkout_url, heartbeat_file))


@app.command()
def break_provider(outage_marker: OutageMarker) -> None:
    """Start an outage: the provider stops answering charges."""
    Outage(outage_marker).start()


@app.command()
def restore_provider(outage_marker: OutageMarker) -> None:
    """End the outage."""
    Outage(outage_marker).end()


@app.command()
def record_deploy(service: deploys.DeployedService, version: str) -> None:
    """Add a deploy to the history. Nothing restarts."""
    with psycopg.connect(DATABASE_FROM_ENVIRONMENT) as connection:
        try:
            deploys.record_deploy(connection, service, version)
        except ValueError as error:
            raise typer.BadParameter(str(error)) from error


def _serve(service: str, api: FastAPI) -> None:
    configure_logging(service)
    uvicorn.run(
        api,
        host="0.0.0.0",  # noqa: S104 - reachable from the other containers; no port is published
        port=HTTP_PORT,
        log_config=None,
        access_log=False,
        timeout_graceful_shutdown=SHUTDOWN_TIMEOUT_SECONDS,
    )


async def _send_orders_to(checkout_url: str, heartbeat_file: Path) -> None:
    async with httpx2.AsyncClient(
        base_url=checkout_url, timeout=CHECKOUT_TIMEOUT_SECONDS
    ) as checkout_client:
        await send_orders(checkout_client, heartbeat_file)
