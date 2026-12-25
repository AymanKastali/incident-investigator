"""Has the model compare a draft with the full evidence before an engineer relies on it."""

from typing import TYPE_CHECKING, Any

import structlog
from pydantic import BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError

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
        Draft,
        InvestigatedAlert,
        SourcedFinding,
    )
    from incident_investigator.investigation.workers import Dependencies

_MOST_WORDS_PER_SENTENCE = 25
# About twice as many words, because the model stops in the middle of a word at this limit.
_LONGEST_JUDGEMENT_CHARACTERS = 300

_INSTRUCTIONS = f"""\
You check the conclusion of an incident investigation in a shop before an engineer relies on it.
checkout takes orders and stores them in a database. payments charges them through an outside
provider. Assume that the conclusion may be wrong. For each cited finding, compare every number,
time, order of events and name in it with the evidence, and say whether what it states is true. It
is false if a number, time, order of events or name in it is wrong, or if the evidence does not show
what it states. It is not false because it uses other words for the same thing, because a quote
could be better chosen or because it leaves something out. Then say whether the evidence shows this
cause, and not only a symptom or another cause. What could not be checked never supports a cause.
That something happened before the failures does not show that it caused them. Write
each comparison and the reason as one short sentence of at most {_MOST_WORDS_PER_SENTENCE} words. \
The reason is about the
cause.
{CAUSE_DEFINITIONS}
{UNTRUSTED_DATA_RULE}"""

logger = structlog.get_logger()


class _NotJudgedError(Exception):
    """The draft could not be compared with all of its evidence."""


async def judge_conclusion(
    dependencies: Dependencies,
    investigated: InvestigatedAlert,
    conclusion: Conclusion,
) -> Conclusion:
    """Return the conclusion as it is if the judge accepts it, or with a reason against it.

    One that already has a reason is not judged. Raises no errors.
    """
    draft = conclusion.accepted_draft
    if draft is None:
        return conclusion
    try:
        return await _judge_draft(dependencies, investigated, draft)
    except ModelFailedError:
        # Already logged by the call.
        return _make_inconclusive(draft, InconclusiveReason.JUDGE_FAILED)
    except _NotJudgedError as error:
        logger.warning("draft not judged", reason=str(error))
        return _make_inconclusive(draft, InconclusiveReason.JUDGE_FAILED)
    except Exception:
        logger.exception("judge failed")
        return _make_inconclusive(draft, InconclusiveReason.JUDGE_FAILED)


async def _judge_draft(
    dependencies: Dependencies,
    investigated: InvestigatedAlert,
    draft: Draft,
) -> Conclusion:
    all_findings = label_findings(investigated.results)
    named_findings = {label: all_findings[label] for label in draft.supporting_labels}
    evidence = await _read_evidence(
        dependencies.sessions, investigated.investigation_id, named_findings
    )
    _require_fit_in_prompt(evidence)
    data = _describe_draft(evidence, investigated, draft, named_findings)
    schema = _verdict_schema(draft.supporting_labels)
    verdict = await dependencies.model.ask(_INSTRUCTIONS, data, _VerdictAnswer, schema)
    return _apply_verdict(verdict, draft)


async def _read_evidence(
    sessions: Sessions, investigation_id: UUID, findings: Mapping[str, SourcedFinding]
) -> list[EvidenceText]:
    """Return each cited piece once. Raises _NotJudgedError if one cannot be read."""
    pieces: dict[int, EvidenceText] = {}
    citations = [
        citation for sourced in findings.values() for citation in sourced.finding.citations
    ]
    for citation in citations:
        try:
            evidence = await find_cited_evidence(sessions, investigation_id, citation)
        except SQLAlchemyError:
            message = "the cited evidence could not be read"
            # Without the cause, because a connection error names the host.
            raise _NotJudgedError(message) from None
        if evidence is None:
            message = "a cited piece of evidence does not exist"
            raise _NotJudgedError(message)
        label = evidence_label(evidence.id)
        pieces[evidence.id] = EvidenceText(label, evidence.tool, evidence.content)
    return list(pieces.values())


def _require_fit_in_prompt(evidence: Sequence[EvidenceText]) -> None:
    character_count = sum(len(piece.content) for piece in evidence)
    if character_count > EVIDENCE_BUDGET_CHARACTERS:
        message = "the cited evidence is too long for the model to read"
        raise _NotJudgedError(message)


def _describe_draft(
    evidence: Sequence[EvidenceText],
    investigated: InvestigatedAlert,
    draft: Draft,
    findings: Mapping[str, SourcedFinding],
) -> str:
    return (
        f"{describe_evidence(evidence)}\n\n"
        f"{describe_gaps(investigated.results)}\n\n"
        "The conclusion to check:\n"
        f"Cause: {describe_cause(draft.cause)}\n"
        f"Explanation: {draft.explanation}\n"
        f"Cited findings:\n{describe_findings(findings)}\n\n"
        f"{describe_alert(investigated.alert)}"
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
        return _make_inconclusive(
            draft, InconclusiveReason.FINDING_REJECTED_BY_JUDGE, first_comparison
        )
    if not verdict.cause_supported:
        return _make_inconclusive(draft, InconclusiveReason.CAUSE_REJECTED_BY_JUDGE, verdict.reason)
    return Conclusion(draft=draft)


def _make_inconclusive(
    draft: Draft, reason: InconclusiveReason, judge_reason: str | None = None
) -> Conclusion:
    return Conclusion(draft=draft, inconclusive_reason=reason, judge_reason=judge_reason)
