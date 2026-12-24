"""Storing orders and their outcome."""

from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from uuid import UUID

    from psycopg import AsyncConnection


async def create_order(connection: AsyncConnection, amount_cents: int) -> UUID:
    """Store a pending order and return its ID."""
    cursor = await connection.execute(
        "INSERT INTO orders (amount_cents) VALUES (%s) RETURNING id", (amount_cents,)
    )
    [(order_id,)] = await cursor.fetchall()
    return order_id


async def finish_order(
    connection: AsyncConnection, order_id: UUID, status: Literal["paid", "failed"]
) -> None:
    """Store the outcome of an order's payment."""
    await connection.execute("UPDATE orders SET status = %s WHERE id = %s", (status, order_id))
