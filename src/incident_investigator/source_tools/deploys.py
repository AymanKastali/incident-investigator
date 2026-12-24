"""Reads the deploy history of the demo's services."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from psycopg import AsyncConnection
from psycopg.rows import class_row

from incident_investigator.source_tools.failures import checking
from incident_investigator.source_tools.outside_text import clean_outside_text
from incident_investigator.source_tools.period import Period, format_time
from incident_investigator.source_tools.tool_answer import ToolAnswer

if TYPE_CHECKING:
    from datetime import datetime

_MAX_DEPLOYS = 20

_NEWEST_DEPLOYS = """
    SELECT service, version, deployed_at, count(*) OVER () AS deploys_in_period
    FROM deploys
    WHERE deployed_at BETWEEN %s AND %s
    ORDER BY deployed_at DESC, id DESC
    LIMIT %s
"""


@dataclass(frozen=True)
class _DeployRow:
    service: str
    version: str
    deployed_at: datetime
    deploys_in_period: int


async def list_deploys(connection_string: str, period: Period) -> ToolAnswer:
    """Describe the deploys in the period, newest first."""
    async with checking("the deploy history"):
        newest_deploys = await _read_newest_deploys(connection_string, period)
    lines = [
        f"Deploys of checkout and payments from {period}",
        *_describe_total(newest_deploys),
        *(_describe_deploy(deploy) for deploy in newest_deploys),
    ]
    return ToolAnswer("\n".join(lines))


async def _read_newest_deploys(connection_string: str, period: Period) -> list[_DeployRow]:
    async with (
        await AsyncConnection.connect(connection_string) as connection,
        connection.cursor(row_factory=class_row(_DeployRow)) as cursor,
    ):
        await cursor.execute(_NEWEST_DEPLOYS, (period.start, period.end, _MAX_DEPLOYS))
        return await cursor.fetchall()


def _describe_total(newest_deploys: list[_DeployRow]) -> list[str]:
    if not newest_deploys:
        return ["No deploys were recorded in this period."]
    deploys_in_period = newest_deploys[0].deploys_in_period
    if deploys_in_period == len(newest_deploys):
        return []
    return [f"{deploys_in_period} deploys; the {_MAX_DEPLOYS} newest follow"]


def _describe_deploy(deploy: _DeployRow) -> str:
    version = clean_outside_text(deploy.version)
    return f"{format_time(deploy.deployed_at)} {deploy.service} {version}"
