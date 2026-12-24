"""What an investigation knows, from the alert to what each worker returned."""

import operator
from collections import Counter
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Any, NotRequired, TypedDict
from uuid import UUID  # noqa: TC003 - Pydantic reads the state's types

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    InstanceOf,
    TypeAdapter,
    ValidationError,
)

from incident_investigator.source_tools.period import (
    Period,  # noqa: TC001 - Pydantic reads the state's types
)

if TYPE_CHECKING:
    from collections.abc import Mapping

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


class WorkerResult(_Frozen):
    """Without findings and gaps it means: checked, and nothing relevant."""

    worker: Worker
    findings: list[Finding]
    gaps: list[Gap]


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


class InvestigationResult(_Frozen):
    """The plan, and one result from each worker."""

    plan: InstanceOf[Plan]
    results: list[InstanceOf[WorkerResult]]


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


def to_result(state: InvestigationState) -> InvestigationResult:
    """Return what a finished run found. Raises InvalidStateError if a part of it is missing."""
    plan = state.get("plan")
    results_per_worker = Counter(result.worker for result in state["results"])
    has_one_result_per_worker = results_per_worker == Counter(Worker)
    if plan is None or not has_one_result_per_worker:
        raise InvalidStateError
    return InvestigationResult(plan=plan, results=state["results"])
