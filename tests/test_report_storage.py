from datetime import UTC, datetime
from uuid import uuid4

import pytest

from incident_investigator.investigation.report_storage import find_report, save_report
from incident_investigator.investigation.state import (
    Alert,
    Category,
    Citation,
    Component,
    Confidence,
    GapKind,
    Inconclusive,
    InconclusiveReason,
    LikelyCause,
    PossibleCause,
    Report,
    ReportedFinding,
    ReportedGap,
    Worker,
)

pytestmark = pytest.mark.anyio

CAUSE = PossibleCause(category=Category.PROVIDER_OUTAGE, component=Component.PROVIDER)
FINDING = ReportedFinding(
    worker=Worker.LOGS,
    statement="Charges failed",
    citations=[Citation(evidence="E7", quote="did not respond")],
)
LIKELY_CAUSE = LikelyCause(
    cause=CAUSE,
    confidence=Confidence.HIGH,
    explanation="It is down.",
    supporting_findings=[FINDING],
)
INCONCLUSIVE = Inconclusive(
    reason=InconclusiveReason.REJECTED_BY_JUDGE, unconfirmed_cause=CAUSE, judge_reason="No."
)


def _report(outcome):
    return Report(
        investigation_id=uuid4(),
        alert=Alert(
            name="OrdersFailing",
            service="checkout",
            summary="83% of orders are failing",
            started_at=datetime(2026, 12, 24, 6, 15, 1, 234567, tzinfo=UTC),
        ),
        outcome=outcome,
        other_findings=[FINDING],
        gaps=[
            ReportedGap(
                worker=Worker.METRICS,
                kind=GapKind.SOURCE_NOT_CHECKED,
                service="payments",
                text="no metrics",
            )
        ],
        workers_without_problems=[Worker.DEPLOYS],
    )


@pytest.mark.parametrize("outcome", [LIKELY_CAUSE, INCONCLUSIVE], ids=["cause", "inconclusive"])
async def test_a_report_is_read_back_as_it_was(sessions, outcome):
    report = _report(outcome)

    assert await save_report(sessions, report) == report
    found = await find_report(sessions, report.investigation_id)
    assert found == report
    assert found is not None
    assert type(found.outcome) is type(outcome)


async def test_the_first_report_stays(sessions):
    first = _report(LIKELY_CAUSE)
    second = first.model_copy(update={"outcome": INCONCLUSIVE})
    await save_report(sessions, first)

    assert await save_report(sessions, second) == first
    assert await find_report(sessions, first.investigation_id) == first


async def test_an_unknown_investigation_has_no_report(sessions):
    assert await find_report(sessions, uuid4()) is None
