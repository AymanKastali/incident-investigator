"""The payments service: charges orders through the payment provider."""

import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import TYPE_CHECKING, Literal
from uuid import UUID

import httpx2
import structlog
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from starlette.routing import Route

from payment_demo.amounts import AmountCents
from payment_demo.logs import milliseconds_since
from payment_demo.metrics import RequestDurations

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

logger = structlog.get_logger()


class PaymentRequest(BaseModel):
    order_id: UUID
    amount_cents: AmountCents


class PaymentSucceeded(BaseModel):
    status: Literal["succeeded"] = "succeeded"


@dataclass(frozen=True)
class ChargeFailure:
    """Why the provider did not accept a charge."""

    reason: str
    log_fields: dict[str, str | int] = field(default_factory=dict)


def create_app(provider: httpx2.AsyncClient) -> FastAPI:
    """Build the payments API. It closes the provider client when it shuts down."""

    @asynccontextmanager
    async def close_provider_on_shutdown(_app: FastAPI) -> AsyncGenerator[None]:
        async with provider:
            yield

    durations = RequestDurations(
        "payments_charge_duration_seconds",
        "Time to charge an order, by outcome.",
        success="succeeded",
        failure="failed",
    )
    app = FastAPI(title="Payments", lifespan=close_provider_on_shutdown)
    app.router.routes.append(Route("/metrics", durations.endpoint()))

    @app.post("/payments")
    async def pay(payment: PaymentRequest) -> PaymentSucceeded:
        with durations.measure():
            return await _pay(provider, payment)

    @app.get("/health")
    async def health() -> None:
        """Answer 200 while the service is running, whatever state the provider is in."""

    return app


async def _pay(provider: httpx2.AsyncClient, payment: PaymentRequest) -> PaymentSucceeded:
    """Charge an order and log the result. Raises HTTPException if the charge fails."""
    started = time.perf_counter()
    failure = await _charge(provider, payment)
    order_logger = logger.bind(
        order_id=str(payment.order_id), duration_ms=milliseconds_since(started)
    )
    if failure is not None:
        order_logger.error(failure.reason, **failure.log_fields)
        raise HTTPException(HTTPStatus.BAD_GATEWAY, "payment failed")
    order_logger.info("payment succeeded")
    return PaymentSucceeded()


async def _charge(provider: httpx2.AsyncClient, payment: PaymentRequest) -> ChargeFailure | None:
    """Charge an order through the provider, and return the failure if there is one."""
    try:
        response = await provider.post("/charges", json=payment.model_dump(mode="json"))
    except httpx2.TimeoutException:
        return ChargeFailure("provider did not respond")
    except httpx2.TransportError as error:
        return ChargeFailure("provider could not be reached", {"error": type(error).__name__})
    except httpx2.RequestError as error:
        return ChargeFailure("provider answer could not be read", {"error": type(error).__name__})
    if not response.is_success:
        return ChargeFailure("provider returned an error", {"status_code": response.status_code})
    return None
