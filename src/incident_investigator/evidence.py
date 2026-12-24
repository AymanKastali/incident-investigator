"""What the source tools returned, kept so that a citation can be checked against it."""

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, Identity, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from incident_investigator.secret_removal import remove_secrets

if TYPE_CHECKING:
    from collections.abc import Mapping

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

type Sessions = async_sessionmaker[AsyncSession]

_LARGEST_ID = 2**63 - 1


class Base(DeclarativeBase):
    """Every table of the investigator's database."""


class Evidence(Base):
    __tablename__ = "evidence"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    investigation_id: Mapped[UUID] = mapped_column(index=True)
    tool: Mapped[str]
    arguments: Mapped[dict[str, str | None]] = mapped_column(JSONB)
    content: Mapped[str]
    collected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


async def save_evidence(
    sessions: Sessions,
    investigation_id: UUID,
    tool: str,
    arguments: Mapping[str, str | None],
    content: str,
) -> Evidence:
    """Store what a tool returned, under a new ID each time.

    The content is stored as it is, because the tool has already removed its secrets. The arguments
    are cleaned here, because the model wrote them.
    """
    arguments_without_secrets = {
        name: None if value is None else remove_secrets(value) for name, value in arguments.items()
    }
    evidence = Evidence(
        investigation_id=investigation_id,
        tool=tool,
        arguments=arguments_without_secrets,
        content=content,
    )
    # Without expiry, so that the caller can read the evidence after the session has closed.
    async with sessions(expire_on_commit=False) as session, session.begin():
        session.add(evidence)
    return evidence


async def find_evidence(
    sessions: Sessions, investigation_id: UUID, evidence_id: int
) -> Evidence | None:
    """Return the evidence with this ID, or None if this investigation has none."""
    # A model can cite any number, and PostgreSQL raises an error for one outside its range.
    is_possible_id = 1 <= evidence_id <= _LARGEST_ID
    if not is_possible_id:
        return None
    matching_evidence = select(Evidence).where(
        Evidence.id == evidence_id, Evidence.investigation_id == investigation_id
    )
    async with sessions() as session:
        return await session.scalar(matching_evidence)
