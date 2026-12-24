from datetime import UTC, datetime
from uuid import uuid4

import pytest

from incident_investigator.investigation.report_storage import save_or_return_first_report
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
    reason=InconclusiveReason.CAUSE_REJECTED_BY_JUDGE, unconfirmed_cause=CAUSE, judge_reason="No."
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
async def test_a_report_is_read_back_as_it_was(sessions, read_report, outcome):
    report = _report(outcome)

    assert await save_or_return_first_report(sessions, report) == report
    found = await read_report(report.investigation_id)
    assert found == report
    assert type(found.outcome) is type(outcome)


async def test_the_first_report_stays(sessions, read_report):
    first = _report(LIKELY_CAUSE)
    second = first.model_copy(update={"outcome": INCONCLUSIVE})
    await save_or_return_first_report(sessions, first)

    assert await save_or_return_first_report(sessions, second) == first
    assert await read_report(first.investigation_id) == first
