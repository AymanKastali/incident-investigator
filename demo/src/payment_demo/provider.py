"""The fake payment provider: accepts charges and publishes a status page."""

import asyncio
from datetime import datetime
from http import HTTPStatus
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from payment_demo.amounts import AmountCents

if TYPE_CHECKING:
    from payment_demo.outage import Outage


class ChargeRequest(BaseModel):
    order_id: UUID
    amount_cents: AmountCents


class ChargeAccepted(BaseModel):
    status: Literal["accepted"] = "accepted"


class StatusPage(BaseModel):
    status: Literal["operational", "major_outage"]
    message: str
    since: datetime | None


def create_app(outage: Outage, hold_seconds: float = 30) -> FastAPI:
    """Build the provider's API. During an outage it holds each charge, then refuses it."""
    app = FastAPI(title="Payment provider")

    @app.post("/charges")
    async def charge(_request: ChargeRequest) -> ChargeAccepted:
        is_operational = outage.started_at() is None
        if is_operational:
            return ChargeAccepted()
        await asyncio.sleep(hold_seconds)
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, "service unavailable")

    @app.get("/status")
    async def status() -> StatusPage:
        outage_start = outage.started_at()
        if outage_start is None:
            return StatusPage(
                status="operational", message="All systems are operational.", since=None
            )
        return StatusPage(
            status="major_outage",
            message="Charge requests are not being processed.",
            since=outage_start,
        )

    @app.get("/health")
    async def health() -> None:
        """Answer 200 while the service is running."""

    return app
