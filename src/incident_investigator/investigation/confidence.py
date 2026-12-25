"""Decides from the sources behind a cause whether it counts, and how sure it is."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from incident_investigator.investigation.state import (
    Category,
    Confidence,
    GapKind,
    InvalidStateError,
    Worker,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from collections.abc import Set as AbstractSet

    from incident_investigator.investigation.state import PossibleCause, WorkerResult


@dataclass(frozen=True)
class _SourceRule:
    """Which sources must support a cause to name it at all, and which more for high confidence."""

    needs_one_of: frozenset[Worker]
    high_needs_all_of: frozenset[Worker]


_SOURCE_RULES = {
    Category.PROVIDER_OUTAGE: _SourceRule(
        needs_one_of=frozenset({Worker.LOGS, Worker.PROVIDER_STATUS}),
        high_needs_all_of=frozenset({Worker.LOGS, Worker.PROVIDER_STATUS}),
    ),
    Category.BAD_DEPLOY: _SourceRule(
        needs_one_of=frozenset({Worker.DEPLOYS}),
        high_needs_all_of=frozenset({Worker.LOGS, Worker.METRICS}),
    ),
    Category.DATABASE_FAILURE: _SourceRule(
        needs_one_of=frozenset({Worker.LOGS}),
        high_needs_all_of=frozenset({Worker.METRICS}),
    ),
    Category.TRAFFIC_SPIKE: _SourceRule(
        needs_one_of=frozenset({Worker.METRICS}),
        high_needs_all_of=frozenset({Worker.LOGS}),
    ),
}

# With any other kind of gap, the source itself was read.
_GAPS_THAT_PREVENT_HIGH = frozenset({GapKind.SOURCE_NOT_CHECKED, GapKind.ANALYSIS_FAILED})


def is_backed(cause: PossibleCause, sources: AbstractSet[Worker]) -> bool:
    """Tell whether findings from these sources are enough to name the cause at all."""
    rule = _SOURCE_RULES[cause.category]
    return not rule.needs_one_of.isdisjoint(sources)


def confidence_in(
    cause: PossibleCause, sources: AbstractSet[Worker], results: Sequence[WorkerResult]
) -> Confidence:
    """Return how sure a cause is that is backed by findings from these sources.

    Raises InvalidStateError if they do not back it, because then it must not be named.
    """
    if not is_backed(cause, sources):
        raise InvalidStateError
    rule = _SOURCE_RULES[cause.category]
    has_all_sources = rule.high_needs_all_of <= sources
    counted_sources = rule.needs_one_of | rule.high_needs_all_of
    was_fully_checked = not _has_gap_that_prevents_high(counted_sources, results)
    is_high = has_all_sources and was_fully_checked
    return Confidence.HIGH if is_high else Confidence.MEDIUM


def _has_gap_that_prevents_high(
    sources: AbstractSet[Worker], results: Sequence[WorkerResult]
) -> bool:
    return any(
        gap.kind in _GAPS_THAT_PREVENT_HIGH
        for result in results
        if result.worker in sources
        for gap in result.gaps
    )
