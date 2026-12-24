"""JSON logging for every process of the investigator."""

import logging
from typing import TYPE_CHECKING

import structlog
from structlog.stdlib import ProcessorFormatter

if TYPE_CHECKING:
    from typing import TextIO

    from structlog.typing import FilteringBoundLogger


def configure_logging(output: TextIO) -> None:
    """Write every log entry, the libraries' included, as one line of JSON."""
    shared_processors = [
        # Adds what a step has bound, such as its investigation.
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        # Not dict_tracebacks, which would also log local variables.
        structlog.processors.format_exc_info,
    ]
    structlog.configure(
        processors=[*shared_processors, ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
    )
    json_formatter = ProcessorFormatter(
        foreign_pre_chain=shared_processors,
        processors=[
            ProcessorFormatter.remove_processors_meta,
            structlog.processors.JSONRenderer(),
        ],
    )

    handler = logging.StreamHandler(output)
    handler.setFormatter(json_formatter)
    logging.basicConfig(handlers=[handler], level=logging.INFO, force=True)

    # At INFO, httpx and httpx2 log addresses with the query in them, and mcp repeats each failed
    # tool call.
    for library in ("httpx", "httpx2", "mcp"):
        logging.getLogger(library).setLevel(logging.WARNING)


def log_error_type(logger: FilteringBoundLogger, event: str, error: Exception) -> None:
    """Log only the type of an error, because its text can name a host or repeat stored data."""
    logger.error(event, error=type(error).__name__)
