"""Investigates the stored alerts, one investigation after another, for as long as we run."""

from typing import TYPE_CHECKING, Never

import structlog
from structlog.contextvars import bound_contextvars

from incident_investigator.json_logging import log_error_type
from incident_investigator.webhook.alert_storage import (
    InvestigationStatus,
    fail_interrupted_investigations,
    set_investigation_status,
    start_oldest_waiting,
)

if TYPE_CHECKING:
    import asyncio
    from collections.abc import Awaitable, Callable
    from uuid import UUID

    from incident_investigator.evidence import Sessions
    from incident_investigator.investigation.state import Alert, Report
    from incident_investigator.webhook.alert_storage import StartedInvestigation

    type Investigate = Callable[[UUID, Alert], Awaitable[Report]]

logger = structlog.get_logger()


async def run_waiting_investigations(
    sessions: Sessions, investigate: Investigate, investigation_stored: asyncio.Event
) -> Never:
    """Run every waiting investigation, the oldest first, and wait for the event when none is left.

    A failed investigation does not end it. An error of its own does, such as a lost database.
    """
    await _fail_and_log_interrupted(sessions)
    while True:
        # Before looking, so that one stored after the last look ends the wait at once.
        investigation_stored.clear()
        while started := await start_oldest_waiting(sessions):
            await _run_and_store_status(sessions, investigate, started)
        await investigation_stored.wait()


async def _fail_and_log_interrupted(sessions: Sessions) -> None:
    for investigation_id in await fail_interrupted_investigations(sessions):
        logger.error("investigation interrupted", investigation_id=str(investigation_id))


async def _run_and_store_status(
    sessions: Sessions, investigate: Investigate, started: StartedInvestigation
) -> None:
    with bound_contextvars(investigation_id=str(started.investigation_id)):
        logger.info("investigation started")
        status = await _investigate_to_status(investigate, started)
        await set_investigation_status(sessions, started.investigation_id, status)


async def _investigate_to_status(
    investigate: Investigate, started: StartedInvestigation
) -> InvestigationStatus:
    try:
        await investigate(started.investigation_id, started.alert)
    except Exception as error:  # noqa: BLE001 - whatever it is, the next investigation must run
        log_error_type(logger, "investigation failed", error)
        return InvestigationStatus.FAILED
    return InvestigationStatus.FINISHED
