"""JSON logging shared by every service of the demo, and the durations they log."""

import logging
import sys
import time
from typing import TYPE_CHECKING

import structlog
from structlog.stdlib import ProcessorFormatter

if TYPE_CHECKING:
    from collections.abc import Sequence

    from structlog.typing import EventDict, Processor, WrappedLogger


def configure_logging(service: str) -> None:
    """Write every log entry, the libraries' included, as one line of JSON on standard output."""
    processors = _processors_for(service)
    structlog.configure(
        processors=[*processors, ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(_json_formatter(processors))
    logging.basicConfig(handlers=[handler], level=logging.INFO, force=True)

    # Both log every request at INFO, which would bury what the services report themselves.
    for library in ("httpx2", "psycopg.pool"):
        logging.getLogger(library).setLevel(logging.WARNING)


def milliseconds_since(start: float) -> int:
    """Return the whole milliseconds since a `time.perf_counter()` reading."""
    elapsed_seconds = time.perf_counter() - start
    return round(elapsed_seconds * 1000)


def _processors_for(service: str) -> Sequence[Processor]:
    def add_service(_logger: WrappedLogger, _method: str, entry: EventDict) -> EventDict:
        entry["service"] = service
        return entry

    return [
        add_service,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        # Not dict_tracebacks, which would also log local variables.
        structlog.processors.format_exc_info,
    ]


def _json_formatter(processors: Sequence[Processor]) -> ProcessorFormatter:
    return ProcessorFormatter(
        foreign_pre_chain=processors,
        processors=[
            ProcessorFormatter.remove_processors_meta,
            structlog.processors.JSONRenderer(),
        ],
    )
