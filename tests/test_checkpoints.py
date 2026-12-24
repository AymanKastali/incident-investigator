from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from incident_investigator.investigation.checkpoints import open_checkpointer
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
    validate_state,
)
from incident_investigator.source_tools.period import Period

pytestmark = pytest.mark.anyio

STARTED_AT = datetime(2026, 12, 24, 6, 15, tzinfo=UTC)
INVESTIGATION = uuid4()
ALERT = Alert(name="a", service="checkout", summary="b", started_at=STARTED_AT)
CAUSE = PossibleCause(category=Category.PROVIDER_OUTAGE, component=Component.PROVIDER)
CITATION = Citation(evidence="E1", quote="did not respond")
REPORTED_FINDING = ReportedFinding(worker=Worker.LOGS, statement="c", citations=[CITATION])
OUTCOMES = [
    LikelyCause(
        cause=CAUSE,
        confidence=Confidence.HIGH,
        explanation="e",
        supporting_findings=[REPORTED_FINDING],
    ),
    Inconclusive(
        reason=InconclusiveReason.CAUSE_REJECTED_BY_JUDGE, unconfirmed_cause=CAUSE, judge_reason="f"
    ),
]
FULL_STATE = {
    "investigation_id": INVESTIGATION,
    "alert": ALERT,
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
            findings=[Finding(statement="c", citations=[CITATION])],
            gaps=[Gap(kind=kind, text="d") for kind in GapKind],
        )
        for worker in Worker
    ],
    "conclusion": Conclusion(
        draft=Draft(cause=CAUSE, explanation="e", supporting_labels=["F1"]),
        inconclusive_reason=InconclusiveReason.CAUSE_REJECTED_BY_JUDGE,
        judge_reason="f",
    ),
}


def _report(outcome):
    return Report(
        investigation_id=INVESTIGATION,
        alert=ALERT,
        outcome=outcome,
        other_findings=[REPORTED_FINDING],
        gaps=[
            ReportedGap(worker=Worker.LOGS, kind=kind, service=None, text="d") for kind in GapKind
        ],
        workers_without_problems=[Worker.DEPLOYS],
    )


@pytest.mark.parametrize("outcome", OUTCOMES, ids=["likely cause", "inconclusive"])
async def test_every_state_type_is_allowed(connection_string, caplog, outcome):
    state = {**FULL_STATE, "report": _report(outcome)}

    async with open_checkpointer(connection_string) as checkpointer:
        loaded = checkpointer.serde.loads_typed(checkpointer.serde.dumps_typed(state))

    assert validate_state(loaded) == state
    assert "Blocked deserialization" not in caplog.text
    # LangGraph skips validation when it cannot rebuild a model, and leaves its parts as dicts.
    assert isinstance(loaded["plan"].possible_causes[0].category, Category)
    assert isinstance(loaded["results"][0].findings[0].citations[0], Citation)
    assert isinstance(loaded["results"][0].gaps[0].kind, GapKind)
    conclusion = loaded["conclusion"]
    assert isinstance(conclusion.draft, Draft)
    assert isinstance(conclusion.draft.cause.category, Category)
    assert isinstance(conclusion.inconclusive_reason, InconclusiveReason)
    report = loaded["report"]
    assert type(report.outcome) is type(outcome)
    assert _enum_types(report.outcome) == _enum_types(outcome)
    assert isinstance(report.gaps[0].kind, GapKind)
    assert isinstance(report.workers_without_problems[0], Worker)


def _enum_types(outcome):
    if isinstance(outcome, LikelyCause):
        worker = outcome.supporting_findings[0].worker
        return [type(outcome.confidence), type(outcome.cause.category), type(worker)]
    return [type(outcome.reason), type(outcome.unconfirmed_cause.component)]
