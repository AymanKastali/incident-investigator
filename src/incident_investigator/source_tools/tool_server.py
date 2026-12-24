"""An MCP server that limits its load, words its errors for a model and logs every tool call."""

import asyncio
import time
from enum import StrEnum
from typing import TYPE_CHECKING, Any

import structlog
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from pydantic import ValidationError

from incident_investigator.source_tools.failures import CouldNotCheckError
from incident_investigator.source_tools.period import RefusedArgumentError

if TYPE_CHECKING:
    from mcp.server.mcpserver import Context
    from mcp.types import CallToolResult, InputRequiredResult
    from pydantic_core import ErrorDetails

_MAX_CALLS_AT_ONCE = 8

logger = structlog.get_logger()


class _Outcome(StrEnum):
    ANSWERED = "answered"
    REFUSED = "refused"
    COULD_NOT_CHECK = "could_not_check"
    BUSY = "busy"
    CANCELLED = "cancelled"
    UNEXPECTED_ERROR = "unexpected_error"


class _BusyError(ToolError):
    """Too many calls are running."""


class ToolServer(MCPServer):
    def __init__(self, name: str) -> None:
        # Leaves logging to the process, and offers no subscriptions because nothing here changes.
        super().__init__(name, log_level=None, subscriptions=False)
        self._running_calls = 0

    async def call_tool(
        self, name: str, arguments: dict[str, Any], context: Context[Any, Any] | None = None
    ) -> CallToolResult | InputRequiredResult:
        """Call a tool. Raises ToolError with the text that the client sees."""
        started = time.perf_counter()
        outcome = _Outcome.UNEXPECTED_ERROR
        try:
            result = await self._call_unless_busy(name, arguments, context)
            outcome = _Outcome.ANSWERED
        except UnexpectedToolError:
            # Its message already hides what happened, and the library logs the cause.
            raise
        except ToolError as error:
            outcome = _outcome_of(error)
            raise ToolError(_explain(error)) from error
        except asyncio.CancelledError:
            outcome = _Outcome.CANCELLED
            raise
        else:
            return result
        finally:
            elapsed_seconds = time.perf_counter() - started
            # Without the arguments and the result, which can hold what a user or a log said.
            logger.info(
                "tool call finished",
                tool=name,
                outcome=outcome,
                duration_ms=round(elapsed_seconds * 1000),
            )

    async def _call_unless_busy(
        self, name: str, arguments: dict[str, Any], context: Context[Any, Any] | None
    ) -> CallToolResult | InputRequiredResult:
        # Refused instead of queued, because time spent in a queue would look like a slow source.
        if self._running_calls >= _MAX_CALLS_AT_ONCE:
            message = "Too many tool calls at once. Try again."
            raise _BusyError(message)
        self._running_calls += 1
        try:
            return await super().call_tool(name, arguments, context)
        finally:
            self._running_calls -= 1


def _outcome_of(error: ToolError) -> _Outcome:
    if isinstance(error, _BusyError):
        return _Outcome.BUSY
    if isinstance(error.__cause__, CouldNotCheckError):
        return _Outcome.COULD_NOT_CHECK
    return _Outcome.REFUSED


def _explain(error: ToolError) -> str:
    """Return the text for the model, without the prefix that the library puts before it."""
    match error.__cause__:
        case ValidationError() as invalid_arguments:
            return f"Refused: {_explain_invalid_arguments(invalid_arguments)}"
        case RefusedArgumentError() as refused_argument:
            return f"Refused: {refused_argument}"
        case ToolError() as original_error:
            return str(original_error)
        case _:
            return str(error)


def _explain_invalid_arguments(error: ValidationError) -> str:
    """Name each argument and what is allowed, but not the value that was sent."""
    problems = error.errors(include_url=False, include_context=False, include_input=False)
    return "; ".join(_describe_problem(problem) for problem in problems)


def _describe_problem(problem: ErrorDetails) -> str:
    argument_name = ".".join(str(part) for part in problem["loc"])
    return f"{argument_name}: {problem['msg']}"
