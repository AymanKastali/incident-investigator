"""What a source tool answers: the text, and which data is missing behind it."""

from dataclasses import dataclass

# Where an MCP result carries the missing data. The prefix keeps it apart from the library's keys.
MISSING_DATA_KEY = "incident-investigator/missing-data"


@dataclass(frozen=True)
class ToolAnswer:
    """The text is evidence. Each entry of missing data is a sentence about what it lacks."""

    text: str
    missing_data: tuple[str, ...] = ()
