from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from incident_investigator.investigation.state import (
    Alert,
    Category,
    Component,
    InvalidStateError,
    Plan,
    PossibleCause,
    Worker,
    WorkerResult,
    to_result,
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
    ],
    ids=["alert", "plan", "result"],
)
def test_refuses_a_part_that_is_a_plain_dict(part):
    with pytest.raises(InvalidStateError):
        validate_state(_state(**part))


def test_refuses_an_empty_state():
    with pytest.raises(InvalidStateError):
        validate_state({})


def test_a_result_holds_the_plan_and_what_each_worker_returned():
    result = to_result(validate_state(_state(plan=PLAN, results=RESULTS)))

    assert result.plan == PLAN
    assert result.results == RESULTS


@pytest.mark.parametrize(
    "parts",
    [
        {"results": RESULTS},
        {"plan": PLAN, "results": RESULTS[:3]},
        {"plan": PLAN, "results": [*RESULTS[:3], RESULTS[0]]},
        {"plan": PLAN, "results": [*RESULTS, RESULTS[0]]},
    ],
    ids=["no plan", "three results", "one worker instead of another", "five results"],
)
def test_a_result_needs_a_plan_and_each_worker_once(parts):
    state = validate_state(_state(**parts))

    with pytest.raises(InvalidStateError):
        to_result(state)


def test_the_error_does_not_repeat_the_state():
    with pytest.raises(InvalidStateError) as caught:
        validate_state(_state(alert=dict(ALERT)))

    assert str(caught.value) == "The saved investigation is incomplete or cannot be read"
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__
