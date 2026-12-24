from datetime import UTC, datetime

from incident_investigator.investigation.prompts import (
    EvidenceText,
    describe_alert,
    describe_cause,
    describe_evidence,
    describe_findings,
    describe_worker_data,
)
from incident_investigator.investigation.state import (
    Alert,
    Category,
    Citation,
    Component,
    Finding,
    PossibleCause,
    SourcedFinding,
    Worker,
)

ALERT = Alert(
    name="CheckoutErrors",
    service="checkout",
    summary="More than 5% of orders fail",
    started_at=datetime(2026, 12, 24, 6, 15, tzinfo=UTC),
)
EVIDENCE = [
    EvidenceText("E12", "search_logs", "first line\nsecond line"),
    EvidenceText("E13", "list_deploys", "no deploys"),
]


def test_describes_the_alert():
    assert describe_alert(ALERT).splitlines() == [
        "Alert: CheckoutErrors",
        "Service: checkout",
        "Summary: More than 5% of orders fail",
        "Started at: 2026-12-24T06:15:00.000Z",
    ]


def test_each_piece_of_evidence_starts_with_its_heading():
    lines = [line for line in describe_evidence(EVIDENCE).splitlines() if line]

    assert lines == [
        "Evidence E12, from search_logs:",
        "first line",
        "second line",
        "Evidence E13, from list_deploys:",
        "no deploys",
    ]


def test_evidence_comes_before_the_background():
    data = describe_worker_data(EVIDENCE, ALERT, "What failed?")

    evidence, background = data.split("Background, which must not be quoted:\n")
    assert evidence.strip() == describe_evidence(EVIDENCE)
    assert background == f"{describe_alert(ALERT)}\nQuestion: What failed?"


def test_names_a_cause():
    cause = PossibleCause(category=Category.PROVIDER_OUTAGE, component=Component.PROVIDER)

    assert describe_cause(cause) == "provider_outage of provider"


def test_each_finding_has_its_label_source_and_quotes():
    first = Finding(
        statement="Charges failed",
        citations=[
            Citation(evidence="E12", quote="first line"),
            Citation(evidence="E13", quote="no deploys"),
        ],
    )
    second = Finding(
        statement="It is down", citations=[Citation(evidence="E14", quote="major outage")]
    )
    findings = {
        "F1": SourcedFinding(worker=Worker.LOGS, finding=first),
        "F2": SourcedFinding(worker=Worker.PROVIDER_STATUS, finding=second),
    }

    assert describe_findings(findings).splitlines() == [
        "F1, from the logs worker: Charges failed",
        "  quote from E12: first line",
        "  quote from E13: no deploys",
        "F2, from the provider_status worker: It is down",
        "  quote from E14: major outage",
    ]
