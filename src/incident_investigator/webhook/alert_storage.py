"""Stores the alerts that were received, and which investigation each one belongs to.

The investigations that wait in this table are the queue of the background run.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import DateTime, Enum, ForeignKey, func, select, tuple_, update
from sqlalchemy.orm import Mapped, mapped_column

from incident_investigator.evidence import Base
from incident_investigator.investigation.state import Alert
from incident_investigator.source_tools.outside_text import clean_outside_text
from incident_investigator.webhook.alert_description import describe_as_one

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy import Row
    from sqlalchemy.ext.asyncio import AsyncSession

    from incident_investigator.evidence import Sessions


class InvestigationStatus(StrEnum):
    """How far an investigation is."""

    WAITING = "waiting"
    RUNNING = "running"
    # There is a stored report, which can be inconclusive.
    FINISHED = "finished"
    # There is no report. The log has the reason.
    FAILED = "failed"


def _values_of(statuses: type[InvestigationStatus]) -> list[str]:
    return [status.value for status in statuses]


# Text and not a type of PostgreSQL, so that a new status needs no migration.
_STATUS_AS_TEXT = Enum(
    InvestigationStatus, native_enum=False, length=None, values_callable=_values_of
)


class AlertInvestigation(Base):
    """An investigation that an alert started. Its report has the same ID."""

    __tablename__ = "alert_investigation"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    status: Mapped[InvestigationStatus] = mapped_column(_STATUS_AS_TEXT)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ReceivedAlert(Base):
    """The stored row of an alert. The same alert has a new start time when it fires again."""

    __tablename__ = "received_alert"

    fingerprint: Mapped[str] = mapped_column(primary_key=True)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    investigation_id: Mapped[UUID] = mapped_column(ForeignKey(AlertInvestigation.id), index=True)
    name: Mapped[str]
    service: Mapped[str]
    summary: Mapped[str]


@dataclass(frozen=True)
class FingerprintedAlert:
    """An alert as Alertmanager sent it. The fingerprint stands for its labels."""

    fingerprint: str
    alert: Alert


@dataclass(frozen=True)
class StorageResult:
    """What storing a notification changed."""

    investigation_id: UUID
    new_alert_count: int
    is_new_investigation: bool


@dataclass(frozen=True)
class StartedInvestigation:
    """An investigation that was just marked as running, with all its alerts described as one."""

    investigation_id: UUID
    alert: Alert


async def store_alerts(
    sessions: Sessions, fired_alerts: Sequence[FingerprintedAlert]
) -> StorageResult:
    """Store the unknown alerts of a notification, all of them or none.

    They join the investigation of a known alert in the same notification, or start a new one.
    Raises IntegrityError if an identical notification is stored at the same time.
    """
    async with sessions() as session, session.begin():
        known_alerts = await _find_known(session, fired_alerts)
        is_new_investigation = not known_alerts
        if is_new_investigation:
            investigation_id = await _add_investigation(session)
        else:
            newest_known_alert = known_alerts[0]
            investigation_id = newest_known_alert.investigation_id

        known_keys = {(known.fingerprint, known.starts_at) for known in known_alerts}
        # By key, so that an alert listed twice is stored once.
        new_alerts = {_key(fired): fired for fired in fired_alerts if _key(fired) not in known_keys}
        session.add_all(_to_row(fired, investigation_id) for fired in new_alerts.values())
    return StorageResult(investigation_id, len(new_alerts), is_new_investigation)


async def _find_known(
    session: AsyncSession, fired_alerts: Sequence[FingerprintedAlert]
) -> Sequence[Row[str, datetime, UUID]]:
    """Return those that are stored already, the ones of the newest investigation first."""
    alert_key = tuple_(ReceivedAlert.fingerprint, ReceivedAlert.starts_at)
    known_alerts = (
        select(ReceivedAlert.fingerprint, ReceivedAlert.starts_at, ReceivedAlert.investigation_id)
        .join(AlertInvestigation)
        .where(alert_key.in_([_key(fired) for fired in fired_alerts]))
        .order_by(AlertInvestigation.received_at.desc())
    )
    return (await session.execute(known_alerts)).all()


def _key(fired: FingerprintedAlert) -> tuple[str, datetime]:
    return fired.fingerprint, fired.alert.started_at


async def _add_investigation(session: AsyncSession) -> UUID:
    investigation_id = uuid4()
    session.add(AlertInvestigation(id=investigation_id, status=InvestigationStatus.WAITING))
    # Now, because its alerts refer to it.
    await session.flush()
    return investigation_id


def _to_row(fired: FingerprintedAlert, investigation_id: UUID) -> ReceivedAlert:
    return ReceivedAlert(
        fingerprint=fired.fingerprint,
        starts_at=fired.alert.started_at,
        investigation_id=investigation_id,
        name=clean_outside_text(fired.alert.name),
        service=clean_outside_text(fired.alert.service),
        summary=clean_outside_text(fired.alert.summary),
    )


async def start_oldest_waiting(sessions: Sessions) -> StartedInvestigation | None:
    """Mark the investigation that has waited longest as running, or return None if none waits."""
    oldest_waiting = (
        select(AlertInvestigation)
        .where(AlertInvestigation.status == InvestigationStatus.WAITING)
        .order_by(AlertInvestigation.received_at)
        .limit(1)
    )
    async with sessions() as session, session.begin():
        investigation = await session.scalar(oldest_waiting)
        if investigation is None:
            return None
        investigation.status = InvestigationStatus.RUNNING
        alerts = await _read_alerts(session, investigation.id)
        return StartedInvestigation(investigation.id, describe_as_one(alerts))


async def _read_alerts(session: AsyncSession, investigation_id: UUID) -> list[Alert]:
    """Return the alerts of an investigation, the first to start first."""
    alerts_by_start = (
        select(ReceivedAlert)
        .where(ReceivedAlert.investigation_id == investigation_id)
        .order_by(ReceivedAlert.starts_at, ReceivedAlert.name, ReceivedAlert.service)
    )
    return [_to_alert(row) for row in await session.scalars(alerts_by_start)]


def _to_alert(row: ReceivedAlert) -> Alert:
    return Alert(name=row.name, service=row.service, summary=row.summary, started_at=row.starts_at)


async def set_investigation_status(
    sessions: Sessions, investigation_id: UUID, status: InvestigationStatus
) -> None:
    change = (
        update(AlertInvestigation)
        .where(AlertInvestigation.id == investigation_id)
        .values(status=status)
    )
    async with sessions() as session, session.begin():
        await session.execute(change)


async def fail_interrupted_investigations(sessions: Sessions) -> list[UUID]:
    """Mark every running investigation as failed and return their IDs.

    Only right before anything runs, when the process that ran them is gone.
    """
    change = (
        update(AlertInvestigation)
        .where(AlertInvestigation.status == InvestigationStatus.RUNNING)
        .values(status=InvestigationStatus.FAILED)
        .returning(AlertInvestigation.id)
    )
    async with sessions() as session, session.begin():
        return list(await session.scalars(change))


async def find_newest_investigation(sessions: Sessions) -> AlertInvestigation | None:
    newest = select(AlertInvestigation).order_by(AlertInvestigation.received_at.desc()).limit(1)
    async with sessions() as session:
        return await session.scalar(newest)
