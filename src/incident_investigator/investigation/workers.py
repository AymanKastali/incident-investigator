"""The four workers. Each looks at one source and returns checked findings, gaps, or both."""

from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Any

import structlog
from pydantic import BaseModel, Field

from incident_investigator.investigation.citations import SHORTEST_QUOTE, is_citation_valid
from incident_investigator.investigation.evidence_collection import EvidenceCollection, Query
from incident_investigator.investigation.language_model import ModelFailedError
from incident_investigator.investigation.prompts import (
    UNTRUSTED_DATA_RULE,
    EvidenceText,
    describe_worker_data,
)
from incident_investigator.investigation.state import (
    MOST_CITATIONS,
    Finding,
    GapKind,
    Worker,
    WorkerResult,
)
from incident_investigator.source_tools import Service
from incident_investigator.source_tools.logs import LogLevel
from incident_investigator.source_tools.period import Period, format_time, to_utc

if TYPE_CHECKING:
    from uuid import UUID

    from incident_investigator.evidence import Sessions
    from incident_investigator.investigation.language_model import LanguageModel
    from incident_investigator.investigation.source_client import SourceTools
    from incident_investigator.investigation.state import Alert

# The rules in monitoring/prometheus/alerts.yml fire within about 90 seconds of a failure. A slower
# rule needs a longer time here. Looking back further than needed would show the model an earlier
# outage, and it would blame that one.
_LOGS_BEFORE_ALERT = timedelta(minutes=2)
# A deploy can cause a problem hours later.
_DEPLOY_HISTORY = timedelta(hours=24)
_MOST_EXTRA_SEARCHES = 2
# The model writes slowly, and its findings take most of the time of an investigation.
_MOST_FINDINGS = 3

_SEARCH_LOGS = "search_logs"

_SUBJECTS = {
    Worker.LOGS: "the logs",
    Worker.METRICS: "the request metrics",
    Worker.DEPLOYS: "the deploy history",
    Worker.PROVIDER_STATUS: "the provider's status page",
}

_SEARCH_INSTRUCTIONS = f"""\
You check {_SUBJECTS[Worker.LOGS]} of one incident in a shop. \
Choose at most {_MOST_EXTRA_SEARCHES} more log searches
that would help answer the question, or none. A search finds lines of one service that contain
exactly the text.
{UNTRUSTED_DATA_RULE}"""

_FINDINGS_INSTRUCTIONS = f"""\
You check {{subject}} of one incident in a shop. \
Report at most {_MOST_FINDINGS} findings that matter for the
incident. Each finding is one short statement of what the evidence shows, \
with 1 or {MOST_CITATIONS} citations. A
citation is the ID of a piece of evidence and a quote of at least {SHORTEST_QUOTE} characters, \
copied from that
evidence exactly. Do not name a cause that the evidence does not show. If nothing in the evidence is
unusual, return no findings. Quote only lines that stand below an evidence heading. Never quote the
background.
{UNTRUSTED_DATA_RULE}"""

logger = structlog.get_logger()


@dataclass(frozen=True)
class Assignment:
    """What one worker has to look into."""

    investigation_id: UUID
    worker: Worker
    alert: Alert
    incident_period: Period
    question: str


@dataclass(frozen=True)
class Dependencies:
    """What an investigation works with."""

    source_tools: SourceTools
    sessions: Sessions
    model: LanguageModel


async def investigate(assignment: Assignment, dependencies: Dependencies) -> WorkerResult:
    """Look at one source. Every failure becomes a gap, because an error would stop the others."""
    worker = assignment.worker
    collection = EvidenceCollection(
        dependencies.source_tools, dependencies.sessions, assignment.investigation_id
    )
    try:
        await _collect_evidence(assignment, dependencies.model, collection)
        checked = await _report_checked_findings(assignment, dependencies, collection)
    except Exception:
        logger.exception("worker failed")
        collection.add_gap(
            GapKind.ANALYSIS_FAILED, f"The {worker} worker failed before it could finish"
        )
        checked = _NO_FINDINGS
    logger.info(
        "worker finished",
        findings=len(checked.findings),
        gaps=len(collection.gaps),
        failed_citations=checked.failed_citation_count,
    )
    return WorkerResult(worker=worker, findings=checked.findings, gaps=collection.gaps)


async def _collect_evidence(
    assignment: Assignment, model: LanguageModel, collection: EvidenceCollection
) -> None:
    for query in _fixed_queries(assignment):
        await collection.run(query)
    if assignment.worker is Worker.LOGS:
        for query in await _choose_searches(assignment, model, collection):
            await collection.run(query)


def _fixed_queries(assignment: Assignment) -> list[Query]:
    incident_period = assignment.incident_period
    match assignment.worker:
        case Worker.LOGS:
            failure_arguments = _period_arguments(_failure_period(assignment))
            counts = [
                Query("count_log_events", {"service": name, **failure_arguments})
                for name in Service
            ]
            errors = [
                Query(_SEARCH_LOGS, {"service": name, "level": LogLevel.ERROR, **failure_arguments})
                for name in Service
            ]
            return [*counts, *errors]
        case Worker.METRICS:
            incident_arguments = _period_arguments(incident_period)
            return [
                Query("get_request_metrics", {"service": name, **incident_arguments})
                for name in Service
            ]
        case Worker.DEPLOYS:
            end = incident_period.end
            return [Query("list_deploys", _period_arguments(Period(end - _DEPLOY_HISTORY, end)))]
        case Worker.PROVIDER_STATUS:
            return [Query("get_provider_status", {})]


def _failure_period(assignment: Assignment) -> Period:
    """Return the period in which the alert's own failure is in the logs."""
    end = assignment.incident_period.end
    # An alert can be ahead of our clock.
    alert_start = min(to_utc(assignment.alert.started_at), end)
    return Period(alert_start - _LOGS_BEFORE_ALERT, end)


def _period_arguments(period: Period) -> dict[str, str]:
    return {"start": format_time(period.start), "end": format_time(period.end)}


async def _choose_searches(
    assignment: Assignment, model: LanguageModel, collection: EvidenceCollection
) -> list[Query]:
    """Let the model ask for more log lines, in the same period."""
    if not collection.evidence:
        return []
    data = describe_worker_data(collection.evidence, assignment.alert, assignment.question)
    schema = _SearchesAnswer.model_json_schema()
    try:
        answer = await model.ask(_SEARCH_INSTRUCTIONS, data, _SearchesAnswer, schema)
    except ModelFailedError as error:
        collection.add_gap(
            GapKind.EXTRA_SEARCH_FAILED,
            f"The {assignment.worker} worker could not choose more searches. {error}",
        )
        return []
    return [search.to_query(_failure_period(assignment)) for search in answer.searches]


class _Search(BaseModel):
    service: Service
    level: LogLevel | None
    text: Annotated[str, Field(min_length=1, max_length=200)] | None

    def to_query(self, period: Period) -> Query:
        arguments = {"service": self.service, "level": self.level, "text": self.text}
        return Query(
            _SEARCH_LOGS,
            {**arguments, **_period_arguments(period)},
            failure_kind=GapKind.EXTRA_SEARCH_FAILED,
        )


# Not a docstring, here and below, because that would become part of the schema.
# What the model must return when it chooses searches.
class _SearchesAnswer(BaseModel):
    searches: list[_Search] = Field(max_length=_MOST_EXTRA_SEARCHES)


@dataclass(frozen=True)
class _CheckedFindings:
    """The findings whose citations all passed, and how many citations did not."""

    findings: list[Finding]
    failed_citation_count: int


_NO_FINDINGS = _CheckedFindings([], failed_citation_count=0)


async def _report_checked_findings(
    assignment: Assignment, dependencies: Dependencies, collection: EvidenceCollection
) -> _CheckedFindings:
    """Return checked findings, and add a gap if there is no answer or a finding was dropped."""
    if not collection.evidence:
        return _NO_FINDINGS
    try:
        findings = await _ask_for_findings(assignment, dependencies.model, collection.evidence)
    except ModelFailedError as error:
        collection.add_gap(
            GapKind.ANALYSIS_FAILED,
            f"The {assignment.worker} worker's question was not answered. {error}",
        )
        return _NO_FINDINGS
    checked = await _check_citations(findings, dependencies.sessions, assignment.investigation_id)
    dropped_count = len(findings) - len(checked.findings)
    if dropped_count > 0:
        collection.add_gap(GapKind.CITATION_REJECTED, _describe_dropped(dropped_count))
    return checked


async def _ask_for_findings(
    assignment: Assignment, model: LanguageModel, evidence: list[EvidenceText]
) -> list[Finding]:
    """Return the problems the model reports, without what is normal or was not found."""
    instructions = _FINDINGS_INSTRUCTIONS.format(subject=_SUBJECTS[assignment.worker])
    data = describe_worker_data(evidence, assignment.alert, assignment.question)
    schema = _findings_schema([piece.label for piece in evidence])
    answer = await model.ask(instructions, data, _FindingsAnswer, schema)
    problems = [
        finding for finding in answer.findings if finding.observation is _Observation.PROBLEM
    ]
    logger.info("findings chosen", reported=len(answer.findings), problems=len(problems))
    return [
        Finding(statement=problem.statement, citations=problem.citations) for problem in problems
    ]


class _Observation(StrEnum):
    PROBLEM = "problem"
    NORMAL = "normal"
    NOTHING_FOUND = "nothing_found"


# The model fills up its list with what is normal or was not found, whatever the instructions say.
# So it labels each finding, and code keeps the problems.
class _LabelledFinding(Finding):
    observation: _Observation


# What the model must return when it reports findings.
class _FindingsAnswer(BaseModel):
    findings: list[_LabelledFinding] = Field(max_length=_MOST_FINDINGS)


def _findings_schema(labels: list[str]) -> dict[str, Any]:
    """Allow only these labels, because the model otherwise cites evidence that does not exist."""
    schema = _FindingsAnswer.model_json_schema()
    citation_fields = schema["$defs"]["Citation"]["properties"]
    citation_fields["evidence"]["enum"] = labels
    return schema


async def _check_citations(
    findings: list[Finding], sessions: Sessions, investigation_id: UUID
) -> _CheckedFindings:
    valid_findings: list[Finding] = []
    failed_citation_count = 0
    for finding in findings:
        failed_citations = [
            citation
            for citation in finding.citations
            if not await is_citation_valid(sessions, investigation_id, citation)
        ]
        failed_citation_count += len(failed_citations)
        if not failed_citations:
            valid_findings.append(finding)
    return _CheckedFindings(valid_findings, failed_citation_count)


def _describe_dropped(count: int) -> str:
    if count == 1:
        return "1 finding was dropped, because a citation in it failed the check"
    return f"{count} findings were dropped, because a citation in each failed the check"
