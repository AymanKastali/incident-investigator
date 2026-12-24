"""Turns a finished investigation into a report with every finding and every gap."""

from collections import Counter
from typing import TYPE_CHECKING

from incident_investigator.investigation.citations import with_single_spaces
from incident_investigator.investigation.confidence import confidence_in
from incident_investigator.investigation.state import (
    Inconclusive,
    InvalidStateError,
    LikelyCause,
    Report,
    ReportedFinding,
    ReportedGap,
    Worker,
    find_sources,
    label_findings,
)
from incident_investigator.source_tools.outside_text import clean_outside_text

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from incident_investigator.investigation.state import (
        Citation,
        Conclusion,
        Draft,
        InvestigatedAlert,
        SourcedFinding,
        WorkerResult,
    )


def build_report(investigated: InvestigatedAlert, conclusion: Conclusion) -> Report:
    """Return the report. Raises InvalidStateError if not every worker has exactly one result."""
    ordered_results = _one_result_per_worker(investigated.results)
    findings = label_findings(ordered_results)
    supporting_labels = _find_supporting_labels(conclusion)
    other_findings = [
        _report_finding(finding)
        for label, finding in findings.items()
        if label not in supporting_labels
    ]
    workers_without_problems = [
        result.worker for result in ordered_results if not result.findings and not result.gaps
    ]
    return Report(
        investigation_id=investigated.investigation_id,
        alert=investigated.alert,
        outcome=_decide_outcome(conclusion, findings, ordered_results),
        other_findings=other_findings,
        gaps=_report_gaps(ordered_results),
        workers_without_problems=workers_without_problems,
    )


def _one_result_per_worker(results: Sequence[WorkerResult]) -> list[WorkerResult]:
    """Return the results in the order of the workers, because LangGraph has its own order."""
    results_per_worker = Counter(result.worker for result in results)
    if results_per_worker != Counter(Worker):
        raise InvalidStateError
    result_of = {result.worker: result for result in results}
    return [result_of[worker] for worker in Worker]


def _find_supporting_labels(conclusion: Conclusion) -> list[str]:
    """Return the labels of the findings that a cause rests on, so none if none was accepted."""
    draft = conclusion.accepted_draft
    return [] if draft is None else draft.supporting_labels


def _decide_outcome(
    conclusion: Conclusion,
    findings: Mapping[str, SourcedFinding],
    results: Sequence[WorkerResult],
) -> LikelyCause | Inconclusive:
    accepted_draft = conclusion.accepted_draft
    if accepted_draft is not None:
        return _build_likely_cause(accepted_draft, findings, results)
    if conclusion.inconclusive_reason is None:
        raise InvalidStateError
    refused_draft = conclusion.draft
    judge_reason = conclusion.judge_reason
    return Inconclusive(
        reason=conclusion.inconclusive_reason,
        unconfirmed_cause=None if refused_draft is None else refused_draft.cause,
        judge_reason=None if judge_reason is None else clean_outside_text(judge_reason),
    )


def _build_likely_cause(
    draft: Draft, findings: Mapping[str, SourcedFinding], results: Sequence[WorkerResult]
) -> LikelyCause:
    supporting_findings = [findings[label] for label in draft.supporting_labels]
    sources = find_sources(draft, findings)
    return LikelyCause(
        cause=draft.cause,
        confidence=confidence_in(draft.cause, sources, results),
        explanation=clean_outside_text(draft.explanation),
        supporting_findings=[_report_finding(finding) for finding in supporting_findings],
    )


def _report_finding(sourced: SourcedFinding) -> ReportedFinding:
    return ReportedFinding(
        worker=sourced.worker,
        statement=clean_outside_text(sourced.finding.statement),
        citations=[_clean_citation(citation) for citation in sourced.finding.citations],
    )


def _clean_citation(citation: Citation) -> Citation:
    """Remove control characters that count as spaces.

    Nothing more, because the evidence is clean already, and cleaning a quote again can change it.
    """
    return citation.model_copy(update={"quote": with_single_spaces(citation.quote)})


def _report_gaps(results: Sequence[WorkerResult]) -> list[ReportedGap]:
    return [
        ReportedGap(
            worker=result.worker,
            kind=gap.kind,
            service=gap.service,
            text=clean_outside_text(gap.text),
        )
        for result in results
        for gap in result.gaps
    ]
