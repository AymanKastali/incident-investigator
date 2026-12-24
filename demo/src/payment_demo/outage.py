"""The provider's outage, which lasts as long as a marker file exists."""

from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path


@dataclass(frozen=True)
class Outage:
    """An outage that started when its marker file was created."""

    marker: Path

    def start(self) -> None:
        # Creating the file only if it is missing keeps the start time of a running outage.
        with suppress(FileExistsError):
            self.marker.touch(exist_ok=False)

    def end(self) -> None:
        self.marker.unlink(missing_ok=True)

    def started_at(self) -> datetime | None:
        """Return when the outage started, or None when there is none."""
        try:
            marker_status = self.marker.stat()
        except FileNotFoundError:
            return None
        return datetime.fromtimestamp(marker_status.st_mtime, UTC)
