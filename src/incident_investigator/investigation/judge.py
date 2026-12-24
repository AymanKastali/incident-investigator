"""Has the model compare a draft with the full evidence before an engineer relies on it."""

from typing import TYPE_CHECKING, Any

import structlog
from pydantic import BaseModel, Field

from incident_investigator.investigation.citations import evidence_label, find_cited_evidence
from incident_investigator.investigation.language_model import ModelFailedError
from incident_investigator.investigation.prompts import (
    CAUSE_DEFINITIONS,
    EVIDENCE_BUDGET_CHARACTERS,
    UNTRUSTED_DATA_RULE,
    EvidenceText,
    describe_alert,
    describe_cause,
    describe_evidence,
    describe_findings,
    describe_gaps,
)
from incident_investigator.investigation.state import (
    Conclusion,
    InconclusiveReason,
    label_findings,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from uuid import UUID

    from incident_investigator.evidence import Sessions
    from incident_investigator.investigation.state import (
        Alert,
        Draft,
        SourcedFinding,
        WorkerResult,
    )
    from incident_investigator.investigation.workers import Dependencies

# Twice what the instructions ask for, because the model stops in the middle of a word at a limit.
_LONGEST_JUDGEMENT_CHARACTERS = 300

_INSTRUCTIONS = f"""\
You check the conclusion of an incident investigation in a shop before an engineer relies on it.
checkout takes orders and stores them in a database. payments charges them through an outside
provider. Assume that the conclusion may be wrong. For each cited finding, compare every number,
time, order of events and name in it with the evidence, and say whether what it states is true. It
is false if a number, time, order of events or name in it is wrong, or if the evidence does not show
what it states. It is not false because it uses other words for the same thing, because a quote
could be better chosen or because it leaves something out. Then say whether the evidence and the
list of what could not be checked show this cause, and not only a symptom or another cause. That
something happened before the failures does not show that it caused them. Write
each comparison and the reason as one short sentence of at most 25 words. The reason is about the
cause.
{CAUSE_DEFINITIONS}
{UNTRUSTED_DATA_RULE}"""

logger = structlog.get_logger()


class _NotJudgedError(Exception):
    """The draft could not be compared with all of its evidence."""


async def judge_conclusion(
    dependencies: Dependencies,
    investigation_id: UUID,
    alert: Alert,
    results: Sequence[WorkerResult],
    conclusion: Conclusion,
) -> Conclusion:
    """Return the conclusion as it is if the judge accepts it, or with a reason against it.

    One that already has a reason is not judged. Raises no errors.
    """
    draft = conclusion.accepted_draft
    if draft is None:
        return conclusion
    try:
        return await _judge_draft(dependencies, investigation_id, alert, results, draft)
    except ModelFailedError:
        # Already logged by the call.
        return _refuse(draft, InconclusiveReason.JUDGE_FAILED)
    except _NotJudgedError as error:
        logger.warning("draft not judged", reason=str(error))
        return _refuse(draft, InconclusiveReason.JUDGE_FAILED)
    except Exception:
        logger.exception("judge failed")
        return _refuse(draft, InconclusiveReason.JUDGE_FAILED)


async def _judge_draft(
    dependencies: Dependencies,
    investigation_id: UUID,
    alert: Alert,
    results: Sequence[WorkerResult],
    draft: Draft,
) -> Conclusion:
    all_findings = label_findings(results)
    named_findings = {label: all_findings[label] for label in draft.supporting_labels}
    evidence = await _read_evidence(dependencies.sessions, investigation_id, named_findings)
    _refuse_if_too_long(evidence)
    data = _describe_draft(evidence, results, draft, named_findings, alert)
    schema = _verdict_schema(draft.supporting_labels)
    verdict = await dependencies.model.ask(_INSTRUCTIONS, data, _VerdictAnswer, schema)
    return _apply_verdict(verdict, draft)


async def _read_evidence(
    sessions: Sessions, investigation_id: UUID, findings: Mapping[str, SourcedFinding]
) -> list[EvidenceText]:
    """Return each cited piece once. Raises _NotJudgedError if one does not exist."""
    pieces: dict[int, EvidenceText] = {}
    citations = [
        citation for sourced in findings.values() for citation in sourced.finding.citations
    ]
    for citation in citations:
        evidence = await find_cited_evidence(sessions, investigation_id, citation)
        if evidence is None:
            message = "a cited piece of evidence does not exist"
            raise _NotJudgedError(message)
        label = evidence_label(evidence.id)
        pieces[evidence.id] = EvidenceText(label, evidence.tool, evidence.content)
    return list(pieces.values())


def _refuse_if_too_long(evidence: Sequence[EvidenceText]) -> None:
    character_count = sum(len(piece.content) for piece in evidence)
    if character_count > EVIDENCE_BUDGET_CHARACTERS:
        message = "the cited evidence is too long for the model to read"
        raise _NotJudgedError(message)


def _describe_draft(
    evidence: Sequence[EvidenceText],
    results: Sequence[WorkerResult],
    draft: Draft,
    findings: Mapping[str, SourcedFinding],
    alert: Alert,
) -> str:
    return (
        f"{describe_evidence(evidence)}\n\n"
        f"{describe_gaps(results)}\n\n"
        "The conclusion to check:\n"
        f"Cause: {describe_cause(draft.cause)}\n"
        f"Explanation: {draft.explanation}\n"
        f"Cited findings:\n{describe_findings(findings)}\n\n"
        f"{describe_alert(alert)}"
    )


class _JudgedFinding(BaseModel):
    finding: str
    comparison: str = Field(max_length=_LONGEST_JUDGEMENT_CHARACTERS)
    supported: bool


# What the model must return. Not a docstring, because that would become part of the schema.
# Each comparison comes before its verdict, so that the model compares before it decides.
class _VerdictAnswer(BaseModel):
    findings: list[_JudgedFinding]
    reason: str = Field(max_length=_LONGEST_JUDGEMENT_CHARACTERS)
    cause_supported: bool


def _verdict_schema(labels: list[str]) -> dict[str, Any]:
    schema = _VerdictAnswer.model_json_schema()
    judged_fields = schema["$defs"][_JudgedFinding.__name__]["properties"]
    judged_fields["finding"]["enum"] = labels
    return schema


def _apply_verdict(verdict: _VerdictAnswer, draft: Draft) -> Conclusion:
    """Accept the draft only if every finding was judged and is true, and the cause is supported."""
    judged_labels = {judged.finding for judged in verdict.findings}
    if judged_labels != set(draft.supporting_labels):
        message = "the judged findings are not the named ones"
        raise _NotJudgedError(message)
    false_findings = [judged for judged in verdict.findings if not judged.supported]
    if false_findings:
        # Not the reason, because it is about the cause and can sound like approval.
        first_comparison = false_findings[0].comparison
        return _refuse(draft, InconclusiveReason.FINDING_REJECTED_BY_JUDGE, first_comparison)
    if not verdict.cause_supported:
        return _refuse(draft, InconclusiveReason.CAUSE_REJECTED_BY_JUDGE, verdict.reason)
    return Conclusion(draft=draft)


def _refuse(
    draft: Draft, reason: InconclusiveReason, judge_reason: str | None = None
) -> Conclusion:
    return Conclusion(draft=draft, inconclusive_reason=reason, judge_reason=judge_reason)
