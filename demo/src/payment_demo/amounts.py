"""The amount of money every API of the demo accepts."""

from typing import Annotated

from pydantic import Field

MAX_AMOUNT_CENTS = 1_000_000

AmountCents = Annotated[int, Field(strict=True, gt=0, le=MAX_AMOUNT_CENTS)]
