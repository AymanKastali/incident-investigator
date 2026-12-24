import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from incident_investigator.investigation.report import build_report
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
    InvalidStateError,
    InvestigatedAlert,
    LikelyCause,
    PossibleCause,
    ReportedFinding,
    ReportedGap,
    Worker,
    WorkerResult,
)

INVESTIGATION = uuid4()
ALERT = Alert(
    name="OrdersFailing",
    service="checkout",
    summary="83% of orders are failing",
    started_at=datetime(2026, 12, 24, 6, 15, tzinfo=UTC),
)
CAUSE = PossibleCause(category=Category.PROVIDER_OUTAGE, component=Component.PROVIDER)
CITATION = Citation(evidence="E7", quote="did not respond")
SECRET_AND_CONTROL_CHARACTERS = "it failed password=abc\x00\x1b[31m"


def _finding(statement, citation=CITATION):
    return Finding(statement=statement, citations=[citation])


def _reported(worker, statement):
    return ReportedFinding(worker=worker, statement=statement, citations=[CITATION])


def _results(logs=(), metrics=(), status=(), logs_gaps=(), metrics_gaps=()):
    """Four results. The deploys worker never has a finding or a gap."""
    return [
        WorkerResult(worker=Worker.LOGS, findings=list(logs), gaps=list(logs_gaps)),
        WorkerResult(worker=Worker.METRICS, findings=list(metrics), gaps=list(metrics_gaps)),
        WorkerResult(worker=Worker.DEPLOYS, findings=[], gaps=[]),
        WorkerResult(worker=Worker.PROVIDER_STATUS, findings=list(status), gaps=[]),
    ]


LOGS_GAP = Gap(kind=GapKind.CITATION_REJECTED, text="1 finding was dropped")
METRICS_GAP = Gap(kind=GapKind.SOURCE_NOT_CHECKED, text="no metrics", service="payments")
# Labelled F1 for the logs, F2 for the metrics and F3 for the provider's status.
RESULTS = _results(
    logs=[_finding("Charges failed")],
    metrics=[_finding("Orders failed")],
    status=[_finding("It is down")],
    logs_gaps=[LOGS_GAP],
    metrics_gaps=[METRICS_GAP],
)
DRAFT = Draft(cause=CAUSE, explanation="It is down.", supporting_labels=["F1", "F3"])


def _build(conclusion, results=RESULTS):
    return build_report(InvestigatedAlert(INVESTIGATION, ALERT, results), conclusion)


@pytest.mark.parametrize(
    ("labels", "confidence"), [(["F1", "F3"], Confidence.HIGH), (["F3"], Confidence.MEDIUM)]
)
def test_an_accepted_draft_is_the_likely_cause(labels, confidence):
    draft = DRAFT.model_copy(update={"supporting_labels": labels})

    report = _build(Conclusion(draft=draft))

    findings = {
        "F1": _reported(Worker.LOGS, "Charges failed"),
        "F2": _reported(Worker.METRICS, "Orders failed"),
        "F3": _reported(Worker.PROVIDER_STATUS, "It is down"),
    }
    assert (report.investigation_id, report.alert) == (INVESTIGATION, ALERT)
    assert report.outcome == LikelyCause(
        cause=CAUSE,
        confidence=confidence,
        explanation="It is down.",
        supporting_findings=[findings[label] for label in labels],
    )
    assert report.other_findings == [
        finding for label, finding in findings.items() if label not in labels
    ]
    assert len(report.gaps) == 2


@pytest.mark.parametrize("draft", [None, DRAFT], ids=["no draft", "draft"])
@pytest.mark.parametrize("reason", InconclusiveReason)
def test_an_inconclusive_report_keeps_everything(reason, draft):
    report = _build(Conclusion(draft=draft, inconclusive_reason=reason))

    assert report.outcome == Inconclusive(
        reason=reason, unconfirmed_cause=None if draft is None else CAUSE
    )
    assert [finding.statement for finding in report.other_findings] == [
        "Charges failed",
        "Orders failed",
        "It is down",
    ]
    assert report.gaps == [
        ReportedGap(
            worker=Worker.LOGS,
            kind=GapKind.CITATION_REJECTED,
            service=None,
            text="1 finding was dropped",
        ),
        ReportedGap(
            worker=Worker.METRICS,
            kind=GapKind.SOURCE_NOT_CHECKED,
            service="payments",
            text="no metrics",
        ),
    ]


def test_a_worker_without_findings_and_gaps_found_no_problem():
    assert _build(Conclusion(draft=DRAFT)).workers_without_problems == [Worker.DEPLOYS]


def test_the_order_of_the_results_does_not_matter():
    conclusion = Conclusion(draft=DRAFT)

    assert _build(conclusion, RESULTS[::-1]) == _build(conclusion)


@pytest.mark.parametrize(
    "results",
    [[], RESULTS[:3], [*RESULTS[:3], RESULTS[0]], [*RESULTS, RESULTS[0]]],
    ids=["none", "three results", "one worker instead of another", "five results"],
)
def test_each_worker_must_have_one_result(results):
    with pytest.raises(InvalidStateError):
        _build(Conclusion(draft=DRAFT), results)


def test_a_conclusion_needs_a_draft_or_a_reason():
    with pytest.raises(ValidationError):
        Conclusion()


def test_model_texts_are_cleaned():
    dirty = SECRET_AND_CONTROL_CHARACTERS
    draft = DRAFT.model_copy(update={"explanation": dirty})
    results = _results(
        logs=[_finding(dirty)],
        metrics=[_finding("Orders failed")],
        status=[_finding(dirty)],
        logs_gaps=[Gap(kind=GapKind.ANALYSIS_FAILED, text=dirty)],
    )
    refused = Conclusion(
        draft=draft,
        inconclusive_reason=InconclusiveReason.CAUSE_REJECTED_BY_JUDGE,
        judge_reason=dirty,
    )

    for conclusion, expected_count in ((Conclusion(draft=draft), 4), (refused, 4)):
        report = json.dumps(_build(conclusion, results).model_dump(mode="json"))
        assert "abc" not in report
        assert "\\u0000" not in report
        assert "\\u001b" not in report
        assert report.count("password=[secret removed]") == expected_count


def test_a_statement_that_cleaning_makes_longer_is_kept():
    statement = "x" * 194 + " pwd=a"
    assert len(statement) == 200

    report = _build(
        Conclusion(inconclusive_reason=InconclusiveReason.NO_CAUSE_FOUND),
        _results(logs=[_finding(statement)]),
    )

    assert report.other_findings[0].statement == "x" * 194 + " pwd=[secret removed]"


def test_a_quote_only_gets_single_spaces():
    citation = Citation(evidence="E7", quote="Authorization:\x0b[secret removed]")

    report = _build(
        Conclusion(inconclusive_reason=InconclusiveReason.NO_CAUSE_FOUND),
        _results(logs=[_finding("It was refused", citation)]),
    )

    (reported_citation,) = report.other_findings[0].citations
    assert reported_citation == Citation(evidence="E7", quote="Authorization: [secret removed]")
