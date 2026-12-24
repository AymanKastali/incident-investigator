"""Storing orders and their outcome."""

from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from uuid import UUID

    from psycopg import AsyncConnection


class OrderOutcome(StrEnum):
    """How an order's payment ended. Until then the database stores the order as pending."""

    PAID = "paid"
    FAILED = "failed"


async def create_order(connection: AsyncConnection, amount_cents: int) -> UUID:
    """Store a pending order and return its ID."""
    cursor = await connection.execute(
        "INSERT INTO orders (amount_cents) VALUES (%s) RETURNING id", (amount_cents,)
    )
    [(order_id,)] = await cursor.fetchall()
    return order_id


async def finish_order(connection: AsyncConnection, order_id: UUID, outcome: OrderOutcome) -> None:
    """Store the outcome of an order's payment."""
    await connection.execute("UPDATE orders SET status = %s WHERE id = %s", (outcome, order_id))
