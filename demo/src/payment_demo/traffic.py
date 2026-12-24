"""The traffic generator: customers placing orders at a constant rate."""

import asyncio
import secrets
from itertools import count
from typing import TYPE_CHECKING

import httpx2
import structlog

from payment_demo.amounts import MAX_AMOUNT_CENTS

if TYPE_CHECKING:
    from pathlib import Path

logger = structlog.get_logger()


async def send_orders(
    checkout: httpx2.AsyncClient, heartbeat_file: Path, interval_seconds: float = 0.5
) -> None:
    """Place an order every interval until cancelled, without waiting for earlier ones.

    The heartbeat file is touched for each order, so a healthcheck can tell that orders still flow.
    """
    event_loop = asyncio.get_running_loop()
    first_order_at = event_loop.time()
    async with asyncio.TaskGroup() as orders:
        for order_number in count():
            # Computed from the first order, so that small delays do not add up.
            order_at = first_order_at + order_number * interval_seconds
            seconds_until_order = order_at - event_loop.time()
            await asyncio.sleep(seconds_until_order)
            orders.create_task(_place_order(checkout))
            await asyncio.to_thread(heartbeat_file.touch)


async def _place_order(checkout: httpx2.AsyncClient) -> None:
    amount_cents = secrets.randbelow(MAX_AMOUNT_CENTS) + 1
    try:
        response = await checkout.post("/orders", json={"amount_cents": amount_cents})
        response.raise_for_status()
    except httpx2.HTTPError as error:
        # Handled here, because an error that escaped would cancel every other order in the group.
        logger.error(  # noqa: TRY400 - a traceback for each order would bury the log
            "order was not placed", error=type(error).__name__
        )
