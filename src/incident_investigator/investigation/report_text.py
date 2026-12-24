"""The printed form of a report."""

from typing import TYPE_CHECKING

from incident_investigator.investigation.state import (
    Category,
    Inconclusive,
    InconclusiveReason,
    LikelyCause,
)
from incident_investigator.source_tools.period import format_time

if TYPE_CHECKING:
    from collections.abc import Sequence

    from incident_investigator.investigation.state import (
        Alert,
        PossibleCause,
        Report,
        ReportedFinding,
        ReportedGap,
        Worker,
    )

# Fixed sentences, because a model that has read untrusted logs must not tell anyone what to do.
_NEXT_STEPS = {
    Category.PROVIDER_OUTAGE: (
        "Confirm the outage with the provider before switching to another one."
    ),
    Category.BAD_DEPLOY: (
        "Compare the time of the deploy with the start of the failures before rolling it back."
    ),
    Category.DATABASE_FAILURE: (
        "Check that the database runs and accepts connections before restarting anything."
    ),
    Category.SERVICE_DOWN: (
        "Check whether the service is running. Broken monitoring looks the same."
    ),
    Category.TRAFFIC_SPIKE: "Find out where the extra requests come from before adding capacity.",
}
_NEXT_STEP_WITHOUT_CAUSE = "Look at any findings and gaps above, and check those sources by hand."

_NOTHING_FOUND = "Every source was checked, and no problem was found."
_NOTHING_FOUND_WITH_GAPS = "There are no findings, and not everything could be checked."
_REASONS = {
    InconclusiveReason.NO_CAUSE_FOUND: "The findings do not show a cause.",
    InconclusiveReason.SYNTHESIZER_FAILED: "The step that draws a conclusion failed.",
    InconclusiveReason.INVENTED_REFERENCE: "The conclusion named a finding that does not exist.",
    InconclusiveReason.NOT_BACKED_BY_NEEDED_SOURCE: (
        "The evidence needed to confirm this cause is missing."
    ),
    InconclusiveReason.FINDING_REJECTED_BY_JUDGE: (
        "The judge found an error in a finding that the cause rests on."
    ),
    InconclusiveReason.CAUSE_REJECTED_BY_JUDGE: (
        "The judge found that the evidence does not show this cause."
    ),
    InconclusiveReason.JUDGE_FAILED: "The conclusion could not be judged.",
}


def format_report(report: Report) -> str:
    """Return the report as an engineer reads it, without the sections that have no content."""
    match report.outcome:
        case LikelyCause() as likely_cause:
            headline = _describe_likely_cause(likely_cause)
            findings = [
                _list_findings("Evidence", likely_cause.supporting_findings),
                _list_findings("Other findings", report.other_findings),
            ]
            next_step = _NEXT_STEPS[likely_cause.cause.category]
        case Inconclusive() as inconclusive:
            headline = _describe_inconclusive(inconclusive, report.gaps)
            findings = [_list_findings("Findings", report.other_findings)]
            next_step = _NEXT_STEP_WITHOUT_CAUSE
    sections = [
        headline,
        _describe_alert(report.alert),
        *findings,
        _list_workers_without_problems(report.workers_without_problems),
        _list_gaps(report.gaps),
        f"Next step: {next_step}\nInvestigation: {report.investigation_id}",
    ]
    return "\n\n".join(section for section in sections if section)


def _describe_likely_cause(likely_cause: LikelyCause) -> str:
    cause = _describe_cause(likely_cause.cause)
    return (
        f"Likely cause: {cause}. Confidence: {likely_cause.confidence}\n{likely_cause.explanation}"
    )


def _describe_inconclusive(inconclusive: Inconclusive, gaps: Sequence[ReportedGap]) -> str:
    lines = [f"Inconclusive: {_describe_reason(inconclusive.reason, gaps)}"]
    if inconclusive.unconfirmed_cause is not None:
        cause = _describe_cause(inconclusive.unconfirmed_cause)
        lines.append(f"Considered, not confirmed: {cause}")
    if inconclusive.judge_reason is not None:
        lines.append(f"The judge's reason: {inconclusive.judge_reason}")
    return "\n".join(lines)


def _describe_reason(reason: InconclusiveReason, gaps: Sequence[ReportedGap]) -> str:
    if reason is InconclusiveReason.NO_FINDINGS:
        return _NOTHING_FOUND_WITH_GAPS if gaps else _NOTHING_FOUND
    return _REASONS[reason]


def _describe_cause(cause: PossibleCause) -> str:
    return f"{_readable(cause.category)} ({_readable(cause.component)})"


def _describe_alert(alert: Alert) -> str:
    return f"Alert: {alert.name}, {alert.service}, started {format_time(alert.started_at)}"


def _list_findings(heading: str, findings: Sequence[ReportedFinding]) -> str:
    return _list_under(heading, [_describe_finding(finding) for finding in findings])


def _describe_finding(finding: ReportedFinding) -> str:
    quotes = [f'  [{citation.evidence}] "{citation.quote}"' for citation in finding.citations]
    return "\n".join([f"{finding.statement} ({_readable(finding.worker)})", *quotes])


def _list_workers_without_problems(workers: Sequence[Worker]) -> str:
    if not workers:
        return ""
    names = ", ".join(_readable(worker) for worker in workers)
    return f"Checked, no problem found: {names}"


def _list_gaps(gaps: Sequence[ReportedGap]) -> str:
    return _list_under("Could not check", [f"{gap.text} ({_readable(gap.worker)})" for gap in gaps])


def _list_under(heading: str, items: Sequence[str]) -> str:
    if not items:
        return ""
    return "\n".join([f"{heading}:", *[f"- {item}" for item in items]])


def _readable(name: str) -> str:
    return name.replace("_", " ")
