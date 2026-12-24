"""Where a run is saved after each step, so that a new process can continue it."""

from typing import TYPE_CHECKING

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

from incident_investigator.investigation.state import (
    Alert,
    Category,
    Citation,
    Component,
    Conclusion,
    Confidence,
    Draft,
    Finding,
    Gap,
    GapKind,
    Inconclusive,
    InconclusiveReason,
    LikelyCause,
    Plan,
    PossibleCause,
    Report,
    ReportedFinding,
    ReportedGap,
    Worker,
    WorkerResult,
)
from incident_investigator.source_tools.period import Period

if TYPE_CHECKING:
    from contextlib import AbstractAsyncContextManager

# Everything a state is made of. Any other type in a checkpoint is not rebuilt.
STATE_TYPES = (
    Alert,
    Category,
    Citation,
    Component,
    Conclusion,
    Confidence,
    Draft,
    Finding,
    Gap,
    GapKind,
    Inconclusive,
    InconclusiveReason,
    LikelyCause,
    Period,
    Plan,
    PossibleCause,
    Report,
    ReportedFinding,
    ReportedGap,
    Worker,
    WorkerResult,
)


def open_checkpointer(connection_string: str) -> AbstractAsyncContextManager[AsyncPostgresSaver]:
    """Connect to the tables that `migrate` creates. An empty string means the PG* variables."""
    serializer = JsonPlusSerializer(allowed_msgpack_modules=STATE_TYPES)
    return AsyncPostgresSaver.from_conn_string(connection_string, serde=serializer)
