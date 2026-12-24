"""Read-only tools that answer questions about the live system."""

from enum import StrEnum


class Service(StrEnum):
    """A service of the demo, under the name its logs and metrics carry."""

    CHECKOUT = "checkout"
    PAYMENTS = "payments"
