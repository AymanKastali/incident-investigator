"""JSON logging for every process of the investigator."""

import logging
import sys
from typing import TYPE_CHECKING

import structlog
from structlog.stdlib import ProcessorFormatter

if TYPE_CHECKING:
    from typing import TextIO


def configure_logging(output: TextIO | None = None) -> None:
    """Write every log entry, the libraries' included, as one line of JSON.

    Without an output it goes to standard output.
    """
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

    handler = logging.StreamHandler(sys.stdout if output is None else output)
    handler.setFormatter(json_formatter)
    logging.basicConfig(handlers=[handler], level=logging.INFO, force=True)

    # At INFO, httpx and httpx2 log addresses with the query in them, and mcp repeats each failed
    # tool call.
    for library in ("httpx", "httpx2", "mcp"):
        logging.getLogger(library).setLevel(logging.WARNING)
