"""Stores each report once, so that it can be read after the investigation."""

from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import DateTime, func
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.orm import Mapped, mapped_column

from incident_investigator.evidence import Base
from incident_investigator.investigation.state import Report

if TYPE_CHECKING:
    from incident_investigator.evidence import Sessions


class SavedReport(Base):
    __tablename__ = "report"

    investigation_id: Mapped[UUID] = mapped_column(primary_key=True)
    content: Mapped[dict[str, Any]] = mapped_column(JSONB)
    saved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


async def save_report(sessions: Sessions, report: Report) -> Report:
    """Store the report and return the stored one.

    An investigation's first report stays, because a resumed step can save a second time.
    """
    save_unless_present = (
        insert(SavedReport)
        .values(investigation_id=report.investigation_id, content=report.model_dump(mode="json"))
        .on_conflict_do_nothing()
    )
    async with sessions() as session, session.begin():
        await session.execute(save_unless_present)
        saved = await session.get_one(SavedReport, report.investigation_id)
        return Report.model_validate(saved.content)


async def find_report(sessions: Sessions, investigation_id: UUID) -> Report | None:
    """Return the report of an investigation, or None if it has none."""
    async with sessions() as session:
        saved = await session.get(SavedReport, investigation_id)
    if saved is None:
        return None
    return Report.model_validate(saved.content)
