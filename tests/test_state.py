from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from incident_investigator.investigation.state import (
    Alert,
    Category,
    Citation,
    Component,
    Finding,
    Inconclusive,
    InconclusiveReason,
    InvalidStateError,
    Plan,
    PossibleCause,
    Report,
    SourcedFinding,
    Worker,
    WorkerResult,
    get_finished_report,
    label_findings,
    validate_state,
)
from incident_investigator.source_tools.period import Period

STARTED_AT = datetime(2026, 12, 24, 6, 15, tzinfo=UTC)
ALERT = Alert(
    name="CheckoutErrors", service="checkout", summary="password=abc", started_at=STARTED_AT
)
PLAN = Plan(
    possible_causes=[
        PossibleCause(category=Category.PROVIDER_OUTAGE, component=Component.PROVIDER)
    ],
    questions={worker: f"What do the {worker} show?" for worker in Worker},
)
RESULTS = [WorkerResult(worker=worker, findings=[], gaps=[]) for worker in Worker]


def _state(**changed):
    return {
        "investigation_id": uuid4(),
        "alert": ALERT,
        "incident_period": Period(STARTED_AT, STARTED_AT + timedelta(minutes=15)),
        "results": [],
        **changed,
    }


def test_accepts_a_state_without_a_plan():
    state = _state()

    assert validate_state(state) == state


def test_accepts_a_complete_state():
    state = _state(plan=PLAN, results=RESULTS)

    assert validate_state(state) == state


@pytest.mark.parametrize(
    "part",
    [
        {"alert": dict(ALERT)},
        {"plan": dict(PLAN)},
        {"results": [*RESULTS[:3], dict(RESULTS[3])]},
        {"conclusion": {"inconclusive_reason": "no_findings"}},
        {"report": {"outcome": {"reason": "no_findings"}}},
    ],
    ids=["alert", "plan", "result", "conclusion", "report"],
)
def test_refuses_a_part_that_is_a_plain_dict(part):
    with pytest.raises(InvalidStateError):
        validate_state(_state(**part))


def test_refuses_an_empty_state():
    with pytest.raises(InvalidStateError):
        validate_state({})


REPORT = Report(
    investigation_id=uuid4(),
    alert=ALERT,
    outcome=Inconclusive(reason=InconclusiveReason.NO_FINDINGS),
    other_findings=[],
    gaps=[],
    workers_without_problems=list(Worker),
)


def test_a_finished_run_has_a_report():
    state = validate_state(_state(plan=PLAN, results=RESULTS, report=REPORT))

    assert get_finished_report(state) == REPORT


def test_an_investigation_without_a_report_cannot_be_read():
    state = validate_state(_state(plan=PLAN, results=RESULTS))

    with pytest.raises(InvalidStateError):
        get_finished_report(state)


def _finding(statement):
    return Finding(
        statement=statement, citations=[Citation(evidence="E1", quote="did not respond")]
    )


def test_findings_are_labelled_in_the_order_of_the_workers():
    status = _finding("The provider reports an outage")
    logs = [_finding("Charges failed"), _finding("Orders failed")]
    results = [
        WorkerResult(worker=Worker.PROVIDER_STATUS, findings=[status], gaps=[]),
        WorkerResult(worker=Worker.LOGS, findings=logs, gaps=[]),
    ]

    assert label_findings(results) == {
        "F1": SourcedFinding(worker=Worker.LOGS, finding=logs[0]),
        "F2": SourcedFinding(worker=Worker.LOGS, finding=logs[1]),
        "F3": SourcedFinding(worker=Worker.PROVIDER_STATUS, finding=status),
    }


def test_without_findings_there_are_no_labels():
    assert label_findings(RESULTS) == {}


def test_the_error_does_not_repeat_the_state():
    with pytest.raises(InvalidStateError) as caught:
        validate_state(_state(alert=dict(ALERT)))

    assert str(caught.value) == "The saved investigation is incomplete or cannot be read"
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__
