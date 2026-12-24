"""Draws a conclusion from the findings: one cause and what supports it, or why there is none."""

from typing import TYPE_CHECKING, Any, Self

import structlog
from pydantic import BaseModel, Field, field_validator, model_validator

from incident_investigator.investigation.confidence import is_backed
from incident_investigator.investigation.language_model import ModelFailedError
from incident_investigator.investigation.prompts import (
    CAUSE_DEFINITIONS,
    UNTRUSTED_DATA_RULE,
    describe_alert,
    describe_cause,
    describe_findings,
)
from incident_investigator.investigation.state import (
    Category,
    Component,
    Conclusion,
    Draft,
    InconclusiveReason,
    PossibleCause,
    label_findings,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from incident_investigator.investigation.language_model import LanguageModel
    from incident_investigator.investigation.state import Alert, SourcedFinding, WorkerResult

_MOST_SUPPORTING_FINDINGS = 4
_LONGEST_EXPLANATION = 300

_INCONCLUSIVE = "inconclusive"
_COMPONENTS_THAT_CAN_FAIL = {
    Category.PROVIDER_OUTAGE: [Component.PROVIDER],
    Category.DATABASE_FAILURE: [Component.DATABASE],
    Category.BAD_DEPLOY: [Component.CHECKOUT, Component.PAYMENTS],
    Category.SERVICE_DOWN: [Component.CHECKOUT, Component.PAYMENTS],
    Category.TRAFFIC_SPIKE: [Component.CHECKOUT, Component.PAYMENTS],
}
_ALLOWED_CAUSES = [
    PossibleCause(category=category, component=component)
    for category, components in _COMPONENTS_THAT_CAN_FAIL.items()
    for component in components
]
_CAUSES_BY_DESCRIPTION = {describe_cause(cause): cause for cause in _ALLOWED_CAUSES}
_CAUSE_CHOICES = [*_CAUSES_BY_DESCRIPTION, _INCONCLUSIVE]

_INSTRUCTIONS = f"""\
You write the conclusion of an incident investigation in a shop. checkout takes orders and stores
them in a database. payments charges them through an outside provider. From the findings, choose the
one cause that explains the alert, or inconclusive if the findings do not show a cause. A symptom,
such as failed orders, is not a cause. The part that is broken is the cause, not the part that shows
the symptom. Explain it in at most two short sentences that use only what the findings say. Then
list the 1 to {_MOST_SUPPORTING_FINDINGS} findings that support the cause best, \
from different sources if possible. For
inconclusive, list none.
{CAUSE_DEFINITIONS}
{UNTRUSTED_DATA_RULE}"""

logger = structlog.get_logger()


async def draw_conclusion(
    model: LanguageModel, alert: Alert, results: Sequence[WorkerResult]
) -> Conclusion:
    """Return a draft for the judge, or the reason why there is none. Raises no errors."""
    try:
        return await _draw_checked_conclusion(model, alert, results)
    except ModelFailedError:
        # Already logged by the call.
        return _without_draft(InconclusiveReason.SYNTHESIZER_FAILED)
    except Exception:
        logger.exception("synthesizer failed")
        return _without_draft(InconclusiveReason.SYNTHESIZER_FAILED)


async def _draw_checked_conclusion(
    model: LanguageModel, alert: Alert, results: Sequence[WorkerResult]
) -> Conclusion:
    findings = label_findings(results)
    if not findings:
        return _without_draft(InconclusiveReason.NO_FINDINGS)
    data = _describe_results(findings, results, alert)
    answer = await model.ask(_INSTRUCTIONS, data, _DraftAnswer, _draft_schema(list(findings)))
    if answer.cause == _INCONCLUSIVE:
        return _without_draft(InconclusiveReason.NO_CAUSE_FOUND)
    draft = answer.to_draft()
    names_unknown_finding = not findings.keys() >= set(draft.supporting_findings)
    if names_unknown_finding:
        return _without_draft(InconclusiveReason.INVENTED_REFERENCE)
    sources = {findings[label].worker for label in draft.supporting_findings}
    if not is_backed(draft.cause, sources, results):
        return Conclusion(
            draft=draft, inconclusive_reason=InconclusiveReason.NOT_BACKED_BY_NEEDED_SOURCE
        )
    return Conclusion(draft=draft)


def _without_draft(reason: InconclusiveReason) -> Conclusion:
    return Conclusion(inconclusive_reason=reason)


def _describe_results(
    findings: Mapping[str, SourcedFinding], results: Sequence[WorkerResult], alert: Alert
) -> str:
    gap_texts = [gap.text for result in results for gap in result.gaps]
    gaps = "\n".join(gap_texts) if gap_texts else "nothing"
    return (
        f"Findings:\n{describe_findings(findings)}\n\n"
        f"Could not be checked:\n{gaps}\n\n"
        f"Background:\n{describe_alert(alert)}"
    )


# What the model must return. Not a docstring, because that would become part of the schema.
# The explanation comes first, so that the model reasons before it chooses.
class _DraftAnswer(BaseModel):
    explanation: str = Field(max_length=_LONGEST_EXPLANATION)
    cause: str
    findings: list[str] = Field(max_length=_MOST_SUPPORTING_FINDINGS)

    @field_validator("cause")
    @classmethod
    def _must_be_a_choice(cls, cause: str) -> str:
        if cause not in _CAUSE_CHOICES:
            message = "not one of the allowed causes"
            raise ValueError(message)
        return cause

    @model_validator(mode="after")
    def _cause_must_have_findings(self) -> Self:
        if self.cause != _INCONCLUSIVE and not self.findings:
            message = "a cause needs findings"
            raise ValueError(message)
        return self

    def to_draft(self) -> Draft:
        labels_without_repetition = list(dict.fromkeys(self.findings))
        return Draft(
            cause=_CAUSES_BY_DESCRIPTION[self.cause],
            explanation=self.explanation,
            supporting_findings=labels_without_repetition,
        )


def _draft_schema(labels: list[str]) -> dict[str, Any]:
    """Allow only causes that are possible and findings that exist."""
    schema = _DraftAnswer.model_json_schema()
    fields = schema["properties"]
    fields["cause"]["enum"] = _CAUSE_CHOICES
    fields["findings"]["items"]["enum"] = labels
    return schema
