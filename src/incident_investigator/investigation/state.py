"""What an investigation knows, from the alert to its report."""

import operator
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Any, NotRequired, Self, TypedDict
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    InstanceOf,
    TypeAdapter,
    ValidationError,
    model_validator,
)

from incident_investigator.source_tools.period import (
    Period,  # noqa: TC001 - Pydantic reads the state's types
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

MOST_CITATIONS = 2


class Worker(StrEnum):
    """A part of the investigation that looks at one source."""

    LOGS = "logs"
    METRICS = "metrics"
    DEPLOYS = "deploys"
    PROVIDER_STATUS = "provider_status"


class Category(StrEnum):
    """What kind of thing went wrong."""

    PROVIDER_OUTAGE = "provider_outage"
    BAD_DEPLOY = "bad_deploy"
    DATABASE_FAILURE = "database_failure"
    SERVICE_DOWN = "service_down"
    TRAFFIC_SPIKE = "traffic_spike"


class Component(StrEnum):
    """The part of the shop that is broken."""

    CHECKOUT = "checkout"
    PAYMENTS = "payments"
    PROVIDER = "provider"
    DATABASE = "database"


class GapKind(StrEnum):
    """Why something could not be checked, for code that must not depend on the wording."""

    SOURCE_NOT_CHECKED = "source_not_checked"
    EXTRA_SEARCH_FAILED = "extra_search_failed"
    CITATION_REJECTED = "citation_rejected"
    ANALYSIS_FAILED = "analysis_failed"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class Alert(_Frozen):
    name: str
    # Any text, because an alert can also name a monitoring service.
    service: str
    summary: str
    started_at: AwareDatetime


class PossibleCause(_Frozen):
    category: Category
    component: Component


class Plan(_Frozen):
    possible_causes: list[PossibleCause]
    questions: dict[Worker, str]


class Citation(_Frozen):
    evidence: str
    quote: str = Field(max_length=200)


class Finding(_Frozen):
    statement: str = Field(min_length=1, max_length=200)
    citations: list[Citation] = Field(min_length=1, max_length=MOST_CITATIONS)


class Gap(_Frozen):
    kind: GapKind
    text: str
    # The service the failed query was about, if it was about one.
    service: str | None = None


class WorkerResult(_Frozen):
    """Without findings and gaps it means: checked, and nothing relevant."""

    worker: Worker
    findings: list[Finding]
    gaps: list[Gap]


class InconclusiveReason(StrEnum):
    """Why a report names no likely cause."""

    NO_FINDINGS = "no_findings"
    NO_CAUSE_FOUND = "no_cause_found"
    SYNTHESIZER_FAILED = "synthesizer_failed"
    INVENTED_REFERENCE = "invented_reference"
    NOT_BACKED_BY_NEEDED_SOURCE = "not_backed_by_needed_source"
    FINDING_REJECTED_BY_JUDGE = "finding_rejected_by_judge"
    CAUSE_REJECTED_BY_JUDGE = "cause_rejected_by_judge"
    JUDGE_FAILED = "judge_failed"


class Confidence(StrEnum):
    """How sure a likely cause is. A weaker one is inconclusive, so there is no "low"."""

    MEDIUM = "medium"
    HIGH = "high"


class Draft(_Frozen):
    """A cause that still has to be checked. It names its findings by their labels, such as F1."""

    cause: PossibleCause
    explanation: str
    supporting_labels: list[str]


class Conclusion(_Frozen):
    """A draft, a reason against naming a cause, or both if the draft was refused."""

    draft: Draft | None = None
    inconclusive_reason: InconclusiveReason | None = None
    judge_reason: str | None = None

    @model_validator(mode="after")
    def _must_say_something(self) -> Self:
        if self.draft is None and self.inconclusive_reason is None:
            message = "a conclusion needs a draft or a reason"
            raise ValueError(message)
        return self

    @property
    def accepted_draft(self) -> Draft | None:
        """The draft, unless there is a reason against it."""
        return self.draft if self.inconclusive_reason is None else None


@dataclass(frozen=True)
class InvestigatedAlert:
    """An alert and what the workers returned about it."""

    investigation_id: UUID
    alert: Alert
    results: Sequence[WorkerResult]


class SourcedFinding(_Frozen):
    worker: Worker
    finding: Finding


# The texts of a report have no length limits, because cleaning can make a text longer.
class ReportedFinding(_Frozen):
    worker: Worker
    statement: str
    citations: list[Citation]


class ReportedGap(_Frozen):
    worker: Worker
    kind: GapKind
    service: str | None
    text: str


class LikelyCause(_Frozen):
    cause: PossibleCause
    confidence: Confidence
    explanation: str
    supporting_findings: list[ReportedFinding]


class Inconclusive(_Frozen):
    reason: InconclusiveReason
    unconfirmed_cause: PossibleCause | None = None
    judge_reason: str | None = None


class Report(_Frozen):
    """What the on-call engineer gets, with every finding and every gap."""

    investigation_id: UUID
    alert: Alert
    outcome: LikelyCause | Inconclusive
    other_findings: list[ReportedFinding]
    gaps: list[ReportedGap]
    workers_without_problems: list[Worker]

    @property
    def finding_count(self) -> int:
        """All findings, whether the cause rests on them or not."""
        if isinstance(self.outcome, LikelyCause):
            return len(self.outcome.supporting_findings) + len(self.other_findings)
        return len(self.other_findings)


class InvestigationState(TypedDict):
    """What the graph saves after each step.

    InstanceOf, because LangGraph loads a part it may not rebuild as a plain dict. Ordinary
    validation would turn that dict into our type, and the problem would go unnoticed.
    """

    investigation_id: UUID
    alert: InstanceOf[Alert]
    incident_period: InstanceOf[Period]
    plan: NotRequired[InstanceOf[Plan]]
    results: Annotated[list[InstanceOf[WorkerResult]], operator.add]
    conclusion: NotRequired[InstanceOf[Conclusion]]
    report: NotRequired[InstanceOf[Report]]


class InvalidStateError(Exception):
    """A saved investigation is not what it should be."""

    def __init__(self) -> None:
        super().__init__("The saved investigation is incomplete or cannot be read")


_STATE_VALIDATOR = TypeAdapter(InvestigationState)


def validate_state(values: Mapping[str, Any]) -> InvestigationState:
    """Check what a checkpoint returned. Raises InvalidStateError if a part is not our type."""
    try:
        return _STATE_VALIDATOR.validate_python(values)
    except ValidationError:
        # Without the cause, because its message repeats the state.
        raise InvalidStateError from None


def get_finished_report(state: InvestigationState) -> Report:
    """Return the report of a finished run. Raises InvalidStateError if it has none."""
    report = state.get("report")
    if report is None:
        raise InvalidStateError
    return report


def label_findings(results: Sequence[WorkerResult]) -> dict[str, SourcedFinding]:
    """Name each finding F1, F2 and so on, always in the same order of workers."""
    findings = [
        SourcedFinding(worker=worker, finding=finding)
        for worker in Worker
        for result in results
        if result.worker is worker
        for finding in result.findings
    ]
    return {f"F{number}": finding for number, finding in enumerate(findings, start=1)}


def find_sources(draft: Draft, findings: Mapping[str, SourcedFinding]) -> set[Worker]:
    """Return the workers whose findings the draft rests on."""
    return {findings[label].worker for label in draft.supporting_labels}
