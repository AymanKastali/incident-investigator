"""Checks whether what a model quotes is really in the evidence."""

import re
from typing import TYPE_CHECKING

from incident_investigator.evidence import find_evidence

if TYPE_CHECKING:
    from collections.abc import Iterator
    from uuid import UUID

    from incident_investigator.evidence import Evidence, Sessions
    from incident_investigator.investigation.state import Citation

# A shorter quote, such as "0", is found almost anywhere.
SHORTEST_QUOTE = 8

_SPACES_AND_QUOTATION_MARKS = " \"'`“”‘’"  # noqa: RUF001 - the curly marks are meant
# At most as many digits as the largest ID has.
_LABEL = re.compile(r"E([0-9]{1,19})")
# A word or a number. A point or comma between digits belongs to the number, as in 0.5 or 1,200.
_WORD_OR_NUMBER = re.compile(r"\w+(?:(?<=\d)[.,](?=\d)\w+)*")


def evidence_label(evidence_id: int) -> str:
    """Return the name under which a model sees the evidence, such as E12."""
    return f"E{evidence_id}"


async def is_citation_valid(sessions: Sessions, investigation_id: UUID, citation: Citation) -> bool:
    """Tell whether this investigation has the evidence and the quote is in it."""
    evidence = await find_cited_evidence(sessions, investigation_id, citation)
    if evidence is None:
        return False
    return is_quoted(citation.quote, evidence.content)


async def find_cited_evidence(
    sessions: Sessions, investigation_id: UUID, citation: Citation
) -> Evidence | None:
    """Return the evidence that a citation names, or None if this investigation has none."""
    label = _LABEL.fullmatch(citation.evidence)
    if label is None:
        return None
    evidence_id = int(label[1])
    return await find_evidence(sessions, investigation_id, evidence_id)


def is_quoted(quote: str, content: str) -> bool:
    """Tell whether the content has the quote, ignoring spacing and surrounding quotation marks.

    A quote that starts or ends inside a word or a number does not count, because "0% failed"
    would be found in "100% failed".
    """
    clean_quote = with_single_spaces(quote).strip(_SPACES_AND_QUOTATION_MARKS)
    if len(clean_quote) < SHORTEST_QUOTE:
        return False
    clean_content = with_single_spaces(content)
    positions_inside_words = _positions_inside_words(clean_content)
    for start in _find_starts(clean_quote, clean_content):
        end = start + len(clean_quote)
        starts_inside_word = start in positions_inside_words
        ends_inside_word = end in positions_inside_words
        if not starts_inside_word and not ends_inside_word:
            return True
    return False


def with_single_spaces(text: str) -> str:
    """Return the text with one space for each run of spaces, line breaks and the like."""
    return " ".join(text.split())


def _positions_inside_words(text: str) -> set[int]:
    return {
        position
        for word in _WORD_OR_NUMBER.finditer(text)
        for position in range(word.start() + 1, word.end())
    }


def _find_starts(quote: str, content: str) -> Iterator[int]:
    """Find every occurrence, also one that overlaps the one before."""
    start = content.find(quote)
    while start != -1:
        yield start
        start = content.find(quote, start + 1)
