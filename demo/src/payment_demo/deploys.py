"""The deploy history: records only, nothing is really deployed."""

from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from psycopg import Connection


class DeployedService(StrEnum):
    CHECKOUT = "checkout"
    PAYMENTS = "payments"


def record_deploy(connection: Connection, service: DeployedService, version: str) -> None:
    """Add a deploy with the current time to the history."""
    is_blank = not version.strip()
    if is_blank:
        message = "the version must not be blank"
        raise ValueError(message)
    connection.execute("INSERT INTO deploys (service, version) VALUES (%s, %s)", (service, version))
