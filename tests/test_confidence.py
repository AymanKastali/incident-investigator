import pytest

from incident_investigator.investigation.confidence import confidence_in, is_backed
from incident_investigator.investigation.state import (
    Category,
    Component,
    Confidence,
    Gap,
    GapKind,
    InvalidStateError,
    PossibleCause,
    Worker,
    WorkerResult,
)

CAUSES = {
    Category.PROVIDER_OUTAGE: PossibleCause(
        category=Category.PROVIDER_OUTAGE, component=Component.PROVIDER
    ),
    Category.BAD_DEPLOY: PossibleCause(category=Category.BAD_DEPLOY, component=Component.PAYMENTS),
    Category.DATABASE_FAILURE: PossibleCause(
        category=Category.DATABASE_FAILURE, component=Component.DATABASE
    ),
    Category.TRAFFIC_SPIKE: PossibleCause(
        category=Category.TRAFFIC_SPIKE, component=Component.CHECKOUT
    ),
    Category.SERVICE_DOWN: PossibleCause(
        category=Category.SERVICE_DOWN, component=Component.PAYMENTS
    ),
}
# A finding from one of these is needed for the cause.
NEEDED = {
    Category.PROVIDER_OUTAGE: {Worker.LOGS, Worker.PROVIDER_STATUS},
    Category.BAD_DEPLOY: {Worker.DEPLOYS},
    Category.DATABASE_FAILURE: {Worker.LOGS},
    Category.TRAFFIC_SPIKE: {Worker.METRICS},
    Category.SERVICE_DOWN: {Worker.METRICS},
}
# High needs findings from all of these.
ALL_FOR_HIGH = {
    Category.PROVIDER_OUTAGE: {Worker.LOGS, Worker.PROVIDER_STATUS},
    Category.BAD_DEPLOY: {Worker.DEPLOYS, Worker.LOGS, Worker.METRICS},
    Category.DATABASE_FAILURE: {Worker.LOGS, Worker.METRICS},
    Category.TRAFFIC_SPIKE: {Worker.METRICS, Worker.LOGS},
}
PAYMENTS_METRICS_GAP = (Worker.METRICS, GapKind.SOURCE_NOT_CHECKED, "payments")


def _results(*gaps):
    """One result per worker, with these gaps: a worker, a kind and a service."""
    return [
        WorkerResult(
            worker=worker,
            findings=[],
            gaps=[
                Gap(kind=kind, text="x", service=service)
                for gap_worker, kind, service in gaps
                if gap_worker is worker
            ],
        )
        for worker in Worker
    ]


@pytest.mark.parametrize("category", Category)
def test_a_cause_without_its_needed_source_is_not_backed(category):
    results = _results(PAYMENTS_METRICS_GAP)

    assert not is_backed(CAUSES[category], set(Worker) - NEEDED[category], results)
    assert not is_backed(CAUSES[category], set(), results)


@pytest.mark.parametrize("category", Category)
def test_a_cause_that_is_not_backed_has_no_confidence(category):
    results = _results(PAYMENTS_METRICS_GAP)

    with pytest.raises(InvalidStateError):
        confidence_in(CAUSES[category], set(Worker) - NEEDED[category], results)


@pytest.mark.parametrize(
    ("category", "source"),
    [(category, source) for category in Category for source in sorted(NEEDED[category])],
)
def test_one_needed_source_backs_a_cause(category, source):
    is_service_down = category is Category.SERVICE_DOWN
    results = _results(PAYMENTS_METRICS_GAP) if is_service_down else _results()

    assert is_backed(CAUSES[category], {source}, results)
    assert confidence_in(CAUSES[category], {source}, results) is Confidence.MEDIUM


@pytest.mark.parametrize("category", ALL_FOR_HIGH)
def test_all_sources_give_high(category):
    confidence = confidence_in(CAUSES[category], ALL_FOR_HIGH[category], _results())

    assert confidence is Confidence.HIGH


@pytest.mark.parametrize(
    ("category", "source"),
    [
        (Category.PROVIDER_OUTAGE, Worker.LOGS),
        (Category.PROVIDER_OUTAGE, Worker.PROVIDER_STATUS),
        (Category.BAD_DEPLOY, Worker.LOGS),
        (Category.BAD_DEPLOY, Worker.METRICS),
        (Category.DATABASE_FAILURE, Worker.METRICS),
        (Category.TRAFFIC_SPIKE, Worker.LOGS),
    ],
)
def test_one_missing_source_prevents_high(category, source):
    other_sources = set(Worker) - {source}

    assert confidence_in(CAUSES[category], other_sources, _results()) is Confidence.MEDIUM


@pytest.mark.parametrize("kind", [GapKind.SOURCE_NOT_CHECKED, GapKind.ANALYSIS_FAILED])
@pytest.mark.parametrize(
    ("category", "source"),
    [(category, source) for category in ALL_FOR_HIGH for source in sorted(ALL_FOR_HIGH[category])],
)
def test_a_gap_in_a_counted_source_prevents_high(category, source, kind):
    results = _results((source, kind, None))

    assert confidence_in(CAUSES[category], set(Worker), results) is Confidence.MEDIUM


@pytest.mark.parametrize("category", ALL_FOR_HIGH)
def test_a_gap_that_does_not_count_keeps_high(category):
    harmless_gaps = [
        (source, kind, None)
        for source in ALL_FOR_HIGH[category]
        for kind in (GapKind.CITATION_REJECTED, GapKind.EXTRA_SEARCH_FAILED)
    ]
    gaps_elsewhere = [
        (source, GapKind.SOURCE_NOT_CHECKED, None)
        for source in set(Worker) - ALL_FOR_HIGH[category]
    ]
    results = _results(*harmless_gaps, *gaps_elsewhere)

    assert confidence_in(CAUSES[category], set(Worker), results) is Confidence.HIGH


@pytest.mark.parametrize(
    ("gaps", "expected"),
    [
        ([], False),
        ([(Worker.METRICS, GapKind.SOURCE_NOT_CHECKED, "checkout")], False),
        ([PAYMENTS_METRICS_GAP], True),
        ([(Worker.LOGS, GapKind.SOURCE_NOT_CHECKED, "payments")], False),
        ([(Worker.METRICS, GapKind.ANALYSIS_FAILED, "payments")], False),
    ],
    ids=["no gap", "other service", "same service", "logs", "analysis failed"],
)
def test_service_down_needs_missing_metrics_of_that_service(gaps, expected):
    cause = CAUSES[Category.SERVICE_DOWN]

    assert is_backed(cause, set(Worker), _results(*gaps)) is expected


def test_service_down_is_never_high():
    results = _results(PAYMENTS_METRICS_GAP)

    confidence = confidence_in(CAUSES[Category.SERVICE_DOWN], set(Worker), results)

    assert confidence is Confidence.MEDIUM
