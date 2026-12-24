from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from incident_investigator.investigation.checkpoints import open_checkpointer
from incident_investigator.investigation.state import (
    Alert,
    Category,
    Citation,
    Component,
    Finding,
    Gap,
    GapKind,
    Plan,
    PossibleCause,
    Worker,
    WorkerResult,
    validate_state,
)
from incident_investigator.source_tools.period import Period

pytestmark = pytest.mark.anyio

STARTED_AT = datetime(2026, 12, 24, 6, 15, tzinfo=UTC)
FULL_STATE = {
    "investigation_id": uuid4(),
    "alert": Alert(name="a", service="checkout", summary="b", started_at=STARTED_AT),
    "incident_period": Period(STARTED_AT, STARTED_AT + timedelta(minutes=15)),
    "plan": Plan(
        possible_causes=[
            PossibleCause(category=category, component=component)
            for category in Category
            for component in Component
        ],
        questions=dict.fromkeys(Worker, "x" * 400),
    ),
    "results": [
        WorkerResult(
            worker=worker,
            findings=[
                Finding(statement="c", citations=[Citation(evidence="E1", quote="did not respond")])
            ],
            gaps=[Gap(kind=kind, text="d") for kind in GapKind],
        )
        for worker in Worker
    ],
}


async def test_every_state_type_is_allowed(connection_string, caplog):
    async with open_checkpointer(connection_string) as checkpointer:
        loaded = checkpointer.serde.loads_typed(checkpointer.serde.dumps_typed(FULL_STATE))

    assert validate_state(loaded) == FULL_STATE
    assert "Blocked deserialization" not in caplog.text
    # LangGraph skips validation when it cannot rebuild a model, and leaves its parts as dicts.
    assert isinstance(loaded["plan"].possible_causes[0].category, Category)
    assert isinstance(loaded["results"][0].findings[0].citations[0], Citation)
    assert isinstance(loaded["results"][0].gaps[0].kind, GapKind)
