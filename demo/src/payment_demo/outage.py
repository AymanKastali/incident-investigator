"""The provider's outage, which lasts as long as a marker file exists."""

from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path


@dataclass(frozen=True)
class Outage:
    """The provider's outage, which is in progress while its marker file exists."""

    marker: Path

    def start(self) -> None:
        """Start the outage. One already in progress keeps its start time."""
        with suppress(FileExistsError):
            self.marker.touch(exist_ok=False)

    def end(self) -> None:
        """End the outage, if there is one."""
        self.marker.unlink(missing_ok=True)

    def started_at(self) -> datetime | None:
        """Return when the outage started, or None when there is none."""
        try:
            marker_status = self.marker.stat()
        except FileNotFoundError:
            return None
        return datetime.fromtimestamp(marker_status.st_mtime, UTC)
