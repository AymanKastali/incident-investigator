"""Runs a worker's queries, saves what they return and records what could not be checked."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from incident_investigator.evidence import save_evidence
from incident_investigator.investigation.citations import evidence_label
from incident_investigator.investigation.prompts import EVIDENCE_BUDGET_CHARACTERS, EvidenceText
from incident_investigator.investigation.source_client import ToolFailedError
from incident_investigator.investigation.state import Gap, GapKind

if TYPE_CHECKING:
    from collections.abc import Mapping
    from uuid import UUID

    from incident_investigator.evidence import Sessions
    from incident_investigator.investigation.source_client import SourceTools


@dataclass(frozen=True)
class Query:
    """A question to one source tool, and the kind of gap it leaves if it fails."""

    tool: str
    arguments: Mapping[str, str | None]
    failure_kind: GapKind = GapKind.SOURCE_NOT_CHECKED

    @property
    def service(self) -> str | None:
        return self.arguments.get("service")

    def __str__(self) -> str:
        return self.tool if self.service is None else f"{self.tool} of {self.service}"


class EvidenceCollection:
    """The evidence that fits in one prompt, in the order collected, and the gaps of one worker."""

    def __init__(self, tools: SourceTools, sessions: Sessions, investigation_id: UUID) -> None:
        self.evidence: list[EvidenceText] = []
        self.gaps: list[Gap] = []
        self._tools = tools
        self._sessions = sessions
        self._investigation_id = investigation_id
        self._remaining_characters = EVIDENCE_BUDGET_CHARACTERS

    async def run(self, query: Query) -> None:
        """Save the answer as evidence. A tool that fails becomes a gap, not an error."""
        try:
            answer = await self._tools.call(query.tool, query.arguments)
        except ToolFailedError as error:
            self.add_gap(query.failure_kind, f"{query}: {error}", query.service)
            return
        evidence = await save_evidence(
            self._sessions, self._investigation_id, query.tool, query.arguments, answer.text
        )
        evidence_text = EvidenceText(evidence_label(evidence.id), query.tool, answer.text)
        self._add_if_it_fits(query, evidence_text)
        self._add_missing_data(query, answer.missing_data)

    def _add_if_it_fits(self, query: Query, evidence: EvidenceText) -> None:
        length = len(evidence.content)
        if length > self._remaining_characters:
            self.add_gap(
                query.failure_kind,
                f"{query}: the result was too long for the model to read",
                query.service,
            )
            return
        self.evidence.append(evidence)
        self._remaining_characters -= length

    def _add_missing_data(self, query: Query, missing_data: list[str] | None) -> None:
        if missing_data is None:
            self.add_gap(
                query.failure_kind,
                f"{query}: missing data could not be ruled out",
                query.service,
            )
            return
        for description in missing_data:
            self.add_gap(GapKind.SOURCE_NOT_CHECKED, description, query.service)

    def add_gap(self, kind: GapKind, text: str, service: str | None = None) -> None:
        """Record a gap once, because two queries can report the same one."""
        gap = Gap(kind=kind, text=text, service=service)
        if gap not in self.gaps:
            self.gaps.append(gap)
