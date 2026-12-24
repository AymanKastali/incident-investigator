from datetime import UTC, datetime
from uuid import UUID

import pytest

from incident_investigator.investigation.report_text import format_report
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

INVESTIGATION = UUID("63b2b6c0-fd15-4034-9393-8afa74a79e67")
ALERT = Alert(
    name="OrdersFailing",
    service="checkout",
    summary="83% of orders are failing",
    started_at=datetime(2026, 12, 24, 8, 34, 38, 413000, tzinfo=UTC),
)
CAUSE = PossibleCause(category=Category.PROVIDER_OUTAGE, component=Component.PROVIDER)
LOGS_FINDING = ReportedFinding(
    worker=Worker.LOGS,
    statement="The payment provider did not respond during the period of checkout failures.",
    citations=[Citation(evidence="E152", quote="152 x error: provider did not respond")],
)
STATUS_FINDING = ReportedFinding(
    worker=Worker.PROVIDER_STATUS,
    statement="The provider reports a major outage.",
    citations=[
        Citation(evidence="E147", quote="Status: major_outage"),
        Citation(evidence="E147", quote="Charge requests are not being processed."),
    ],
)
METRICS_FINDING = ReportedFinding(
    worker=Worker.METRICS,
    statement="Checkout failed 83% of requests.",
    citations=[Citation(evidence="E150", quote="83% failed")],
)
DROPPED_FINDING = ReportedGap(
    worker=Worker.LOGS,
    kind=GapKind.CITATION_REJECTED,
    service=None,
    text="1 finding was dropped, because a citation in it failed the check",
)


def _text(outcome, findings=(), gaps=(), without_problems=()):
    report = Report(
        investigation_id=INVESTIGATION,
        alert=ALERT,
        outcome=outcome,
        other_findings=list(findings),
        gaps=list(gaps),
        workers_without_problems=list(without_problems),
    )
    return format_report(report)


def test_a_likely_cause():
    outcome = LikelyCause(
        cause=CAUSE,
        confidence=Confidence.HIGH,
        explanation="The payment provider reports a major outage, so orders failed.",
        supporting_findings=[LOGS_FINDING, STATUS_FINDING],
    )

    text = _text(outcome, [METRICS_FINDING], [DROPPED_FINDING], [Worker.DEPLOYS])

    assert (
        text
        == """\
Likely cause: provider outage (provider). Confidence: high
The payment provider reports a major outage, so orders failed.

Alert: OrdersFailing, checkout, started 2026-12-24T08:34:38.413Z

Evidence:
- The payment provider did not respond during the period of checkout failures. (logs)
  [E152] "152 x error: provider did not respond"
- The provider reports a major outage. (provider status)
  [E147] "Status: major_outage"
  [E147] "Charge requests are not being processed."

Other findings:
- Checkout failed 83% of requests. (metrics)
  [E150] "83% failed"

Checked, no problem found: deploys

Could not check:
- 1 finding was dropped, because a citation in it failed the check (logs)

Next step: Confirm the outage with the provider before switching to another one.
Investigation: 63b2b6c0-fd15-4034-9393-8afa74a79e67"""
    )


def test_refused_by_the_judge():
    outcome = Inconclusive(
        reason=InconclusiveReason.CAUSE_REJECTED_BY_JUDGE,
        unconfirmed_cause=CAUSE,
        judge_reason="It is only a symptom.",
    )
    without_problems = [Worker.DEPLOYS, Worker.PROVIDER_STATUS]

    assert (
        _text(outcome, [METRICS_FINDING], without_problems=without_problems)
        == """\
Inconclusive: The judge found that the evidence does not show this cause.
Considered, not confirmed: provider outage (provider)
The judge's reason: It is only a symptom.

Alert: OrdersFailing, checkout, started 2026-12-24T08:34:38.413Z

Findings:
- Checkout failed 83% of requests. (metrics)
  [E150] "83% failed"

Checked, no problem found: deploys, provider status

Next step: Look at any findings and gaps above, and check those sources by hand.
Investigation: 63b2b6c0-fd15-4034-9393-8afa74a79e67"""
    )


def test_no_findings_but_a_gap():
    outcome = Inconclusive(reason=InconclusiveReason.NO_FINDINGS)

    assert (
        _text(outcome, gaps=[DROPPED_FINDING])
        == """\
Inconclusive: There are no findings, and not everything could be checked.

Alert: OrdersFailing, checkout, started 2026-12-24T08:34:38.413Z

Could not check:
- 1 finding was dropped, because a citation in it failed the check (logs)

Next step: Look at any findings and gaps above, and check those sources by hand.
Investigation: 63b2b6c0-fd15-4034-9393-8afa74a79e67"""
    )


def test_everything_was_checked():
    outcome = Inconclusive(reason=InconclusiveReason.NO_FINDINGS)

    assert (
        _text(outcome, without_problems=Worker)
        == """\
Inconclusive: Every source was checked, and no problem was found.

Alert: OrdersFailing, checkout, started 2026-12-24T08:34:38.413Z

Checked, no problem found: logs, metrics, deploys, provider status

Next step: Look at any findings and gaps above, and check those sources by hand.
Investigation: 63b2b6c0-fd15-4034-9393-8afa74a79e67"""
    )


@pytest.mark.parametrize(
    ("reason", "sentence"),
    [
        (InconclusiveReason.NO_CAUSE_FOUND, "The findings do not show a cause."),
        (InconclusiveReason.SYNTHESIZER_FAILED, "The step that draws a conclusion failed."),
        (
            InconclusiveReason.INVENTED_REFERENCE,
            "The conclusion named a finding that does not exist.",
        ),
        (
            InconclusiveReason.NOT_BACKED_BY_NEEDED_SOURCE,
            "The evidence needed to confirm this cause is missing.",
        ),
        (
            InconclusiveReason.FINDING_REJECTED_BY_JUDGE,
            "The judge found an error in a finding that the cause rests on.",
        ),
        (InconclusiveReason.JUDGE_FAILED, "The conclusion could not be judged."),
    ],
)
def test_each_reason_has_its_sentence(reason, sentence):
    text = _text(Inconclusive(reason=reason), [METRICS_FINDING])

    assert text.splitlines()[0] == f"Inconclusive: {sentence}"


@pytest.mark.parametrize(
    ("category", "next_step"),
    [
        (
            Category.BAD_DEPLOY,
            "Compare the time of the deploy with the start of the failures before rolling it back.",
        ),
        (
            Category.DATABASE_FAILURE,
            "Check that the database runs and accepts connections before restarting anything.",
        ),
        (
            Category.SERVICE_DOWN,
            "Check whether the service is running. Broken monitoring looks the same.",
        ),
        (
            Category.TRAFFIC_SPIKE,
            "Find out where the extra requests come from before adding capacity.",
        ),
    ],
)
def test_each_category_has_its_next_step(category, next_step):
    outcome = LikelyCause(
        cause=PossibleCause(category=category, component=Component.PAYMENTS),
        confidence=Confidence.MEDIUM,
        explanation="It broke.",
        supporting_findings=[METRICS_FINDING],
    )

    assert f"\nNext step: {next_step}\n" in _text(outcome)
