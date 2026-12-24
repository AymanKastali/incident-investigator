from datetime import UTC, datetime

from incident_investigator.investigation.prompts import (
    EvidenceText,
    describe_alert,
    describe_evidence,
    describe_worker_data,
)
from incident_investigator.investigation.state import Alert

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
