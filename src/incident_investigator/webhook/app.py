"""The webhook that Alertmanager calls. It stores the alerts and answers at once."""

from http import HTTPStatus
from typing import TYPE_CHECKING, Annotated

import structlog
from fastapi import FastAPI, HTTPException
from pydantic import AfterValidator, AwareDatetime, BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError

from incident_investigator.http_service import HEALTH_PATH, TokenCheck
from incident_investigator.investigation.state import Alert
from incident_investigator.json_logging import log_error_type
from incident_investigator.source_tools.period import to_utc
from incident_investigator.webhook.alert_storage import FingerprintedAlert, store_alerts

if TYPE_CHECKING:
    import asyncio

    from incident_investigator.evidence import Sessions
    from incident_investigator.webhook.alert_storage import StorageResult

logger = structlog.get_logger()

type _Text = Annotated[str, Field(min_length=1)]


# PostgreSQL would store a time outside Python's years, but the background run could never read it.
type _StartTime = Annotated[AwareDatetime, AfterValidator(to_utc)]


class _Labels(BaseModel):
    alertname: _Text
    service: _Text


class _Annotations(BaseModel):
    summary: _Text


class _NotifiedAlert(BaseModel):
    fingerprint: str = Field(pattern=r"^[0-9a-f]{16}$")
    starts_at: _StartTime = Field(alias="startsAt")
    labels: _Labels
    annotations: _Annotations


class _Notification(BaseModel):
    """The part of Alertmanager's message that is used. Its other fields are ignored."""

    alerts: list[_NotifiedAlert] = Field(min_length=1)


def create_app(sessions: Sessions, token: str, investigation_stored: asyncio.Event) -> FastAPI:
    """Build the webhook. Every request but the health check must carry the token.

    It sets the event when a new investigation waits.
    """
    # Without a schema there are no documentation pages either.
    app = FastAPI(openapi_url=None)
    app.add_middleware(TokenCheck, token=token)

    @app.post("/alerts", status_code=HTTPStatus.ACCEPTED)
    async def receive_alerts(notification: _Notification) -> None:
        stored = await _store_or_ask_for_retry(sessions, notification)
        logger.info(
            "alerts received",
            investigation_id=str(stored.investigation_id),
            new_alerts=stored.new_alert_count,
        )
        if stored.is_new_investigation:
            investigation_stored.set()

    @app.get(HEALTH_PATH)
    async def health() -> None:
        """Answer 200 while the service is running, whatever state the database is in."""

    return app


async def _store_or_ask_for_retry(sessions: Sessions, notification: _Notification) -> StorageResult:
    fired_alerts = [_to_fired_alert(notified) for notified in notification.alerts]
    try:
        return await store_alerts(sessions, fired_alerts)
    except SQLAlchemyError as error:
        log_error_type(logger, "alerts not stored", error)
        # Alertmanager tries again after a 5xx, but not after a 4xx.
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE) from None


def _to_fired_alert(notified: _NotifiedAlert) -> FingerprintedAlert:
    alert = Alert(
        name=notified.labels.alertname,
        service=notified.labels.service,
        summary=notified.annotations.summary,
        started_at=notified.starts_at,
    )
    return FingerprintedAlert(notified.fingerprint, alert)
