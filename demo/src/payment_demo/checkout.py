"""The checkout service: stores orders and has payments charge them."""

import time
from contextlib import asynccontextmanager
from http import HTTPStatus
from typing import TYPE_CHECKING, Literal
from uuid import UUID

import httpx2
import structlog
from fastapi import FastAPI, HTTPException
from psycopg_pool import AsyncConnectionPool, PoolTimeout
from pydantic import BaseModel
from starlette.routing import Route

from payment_demo.amounts import AmountCents
from payment_demo.logs import milliseconds_since
from payment_demo.metrics import RequestDurations
from payment_demo.orders import OrderOutcome, create_order, finish_order

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

# Shorter than the healthcheck timeout in compose.yaml, so /health can answer before it is cut off.
DATABASE_TIMEOUT_SECONDS = 2

logger = structlog.get_logger()


class OrderRequest(BaseModel):
    amount_cents: AmountCents


class PaidOrder(BaseModel):
    order_id: UUID
    status: Literal[OrderOutcome.PAID] = OrderOutcome.PAID


def create_app(database_connection_string: str, payments: httpx2.AsyncClient) -> FastAPI:
    """Build the checkout API. It closes the payments client when it shuts down."""
    database = AsyncConnectionPool(
        database_connection_string,
        open=False,
        timeout=DATABASE_TIMEOUT_SECONDS,
        check=AsyncConnectionPool.check_connection,
    )

    @asynccontextmanager
    async def manage_connections(_app: FastAPI) -> AsyncGenerator[None]:
        async with payments, database:
            yield

    durations = RequestDurations(
        "checkout_order_duration_seconds",
        "Time to handle an order, by outcome.",
        success=OrderOutcome.PAID,
        failure=OrderOutcome.FAILED,
    )
    app = FastAPI(title="Checkout", lifespan=manage_connections)
    app.router.routes.append(Route("/metrics", durations.endpoint()))

    @app.post("/orders", status_code=HTTPStatus.CREATED)
    async def place_order(order: OrderRequest) -> PaidOrder:
        with durations.measure():
            return await _place_order(database, payments, order)

    @app.get("/health")
    async def health() -> None:
        """Answer 200 while the database answers, whatever state payments is in."""
        try:
            # Taking a connection from the pool checks that it works.
            async with database.connection():
                return
        except PoolTimeout as error:
            raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, "database unavailable") from error

    return app


async def _place_order(
    database: AsyncConnectionPool, payments: httpx2.AsyncClient, order: OrderRequest
) -> PaidOrder:
    """Store an order and have payments charge it. Raises HTTPException if the payment fails."""
    started = time.perf_counter()
    # The connection goes back to the pool before the payment. Otherwise a provider outage
    # would use up the connections and look like a database problem.
    async with database.connection() as connection:
        order_id = await create_order(connection, order.amount_cents)

    order_logger = logger.bind(order_id=str(order_id))
    try:
        await _pay(payments, order_id, order.amount_cents)
    except httpx2.HTTPError as error:
        await _store_outcome(database, order_id, OrderOutcome.FAILED)
        order_logger.error(  # noqa: TRY400 - a traceback for each order would bury the log
            "order failed",
            error=type(error).__name__,
            duration_ms=milliseconds_since(started),
        )
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, "payment failed") from error

    await _store_outcome(database, order_id, OrderOutcome.PAID)
    order_logger.info("order paid", duration_ms=milliseconds_since(started))
    return PaidOrder(order_id=order_id)


async def _pay(payments: httpx2.AsyncClient, order_id: UUID, amount_cents: int) -> None:
    """Ask payments to charge an order. Raises httpx2.HTTPError if that fails."""
    payment = {"order_id": str(order_id), "amount_cents": amount_cents}
    response = await payments.post("/payments", json=payment)
    response.raise_for_status()


async def _store_outcome(
    database: AsyncConnectionPool, order_id: UUID, outcome: OrderOutcome
) -> None:
    async with database.connection() as connection:
        await finish_order(connection, order_id, outcome)
