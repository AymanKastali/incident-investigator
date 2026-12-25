"""Runs the webhook and the background run together, in one process."""

import asyncio
from typing import TYPE_CHECKING

from incident_investigator.http_service import create_server
from incident_investigator.webhook.app import create_app
from incident_investigator.webhook.background_run import run_waiting_investigations

if TYPE_CHECKING:
    from incident_investigator.evidence import Sessions
    from incident_investigator.webhook.background_run import Investigate


async def serve_webhook(sessions: Sessions, token: str, investigate: Investigate) -> None:
    """Answer the webhook and investigate at the same time. Ends when either of them ends."""
    investigation_stored = asyncio.Event()
    webhook_app = create_app(sessions, token, investigation_stored)
    server = create_server(webhook_app)

    def stop_server(_ended_run: asyncio.Task[None]) -> None:
        server.should_exit = True

    background_run = asyncio.create_task(
        run_waiting_investigations(sessions, investigate, investigation_stored)
    )
    # Otherwise the webhook would keep accepting alerts that nobody investigates.
    background_run.add_done_callback(stop_server)
    # SIGTERM ends the process in here. The next start marks an interrupted investigation as failed.
    await server.serve()
    await _cancel_or_raise_its_error(background_run)


async def _cancel_or_raise_its_error(task: asyncio.Task[None]) -> None:
    task.cancel()
    await asyncio.wait([task])
    if not task.cancelled():
        task.result()
