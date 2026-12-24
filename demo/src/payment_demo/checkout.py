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

from payment_demo.amounts import AmountCents
from payment_demo.logs import milliseconds_since
from payment_demo.orders import create_order, finish_order

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

DATABASE_TIMEOUT_SECONDS = 2

logger = structlog.get_logger()


class OrderRequest(BaseModel):
    amount_cents: AmountCents


class PaidOrder(BaseModel):
    order_id: UUID
    status: Literal["paid"] = "paid"


def create_app(conninfo: str, payments: httpx2.AsyncClient) -> FastAPI:
    """Build the checkout API. It closes the payments client when it shuts down."""
    database = AsyncConnectionPool(
        conninfo,
        open=False,
        timeout=DATABASE_TIMEOUT_SECONDS,
        check=AsyncConnectionPool.check_connection,
    )

    @asynccontextmanager
    async def manage_connections(_app: FastAPI) -> AsyncGenerator[None]:
        async with payments, database:
            yield

    app = FastAPI(title="Checkout", lifespan=manage_connections)

    @app.post("/orders", status_code=HTTPStatus.CREATED)
    async def place_order(order: OrderRequest) -> PaidOrder:
        started = time.perf_counter()
        # The connection goes back to the pool before the payment. Otherwise a provider outage
        # would use up the connections and look like a database problem.
        async with database.connection() as connection:
            order_id = await create_order(connection, order.amount_cents)

        payment_error = await _pay(payments, order_id, order.amount_cents)
        status = "paid" if payment_error is None else "failed"
        async with database.connection() as connection:
            await finish_order(connection, order_id, status)

        order_logger = logger.bind(order_id=str(order_id), duration_ms=milliseconds_since(started))
        if payment_error is not None:
            order_logger.error("order failed", error=type(payment_error).__name__)
            raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, "payment failed")
        order_logger.info("order paid")
        return PaidOrder(order_id=order_id)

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


async def _pay(
    payments: httpx2.AsyncClient, order_id: UUID, amount_cents: int
) -> httpx2.HTTPError | None:
    """Ask payments to charge an order, and return the error if that fails."""
    payment = {"order_id": str(order_id), "amount_cents": amount_cents}
    try:
        response = await payments.post("/payments", json=payment)
        response.raise_for_status()
    except httpx2.HTTPError as error:
        return error
    return None
