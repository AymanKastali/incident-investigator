"""Asks the model one question at a time and validates its answer."""

import asyncio
import json
import time
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

import httpx
import ollama
import structlog
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_ollama import ChatOllama
from pydantic import BaseModel, ValidationError

if TYPE_CHECKING:
    from collections.abc import Generator

    from langchain_core.messages import BaseMessage

_CONTEXT_TOKENS = 8192
_LONGEST_ANSWER_TOKENS = 2048

logger = structlog.get_logger()


class _Outcome(StrEnum):
    ANSWERED = "answered"
    CUT_OFF = "cut_off"
    MALFORMED = "malformed"
    UNAVAILABLE = "unavailable"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"
    UNEXPECTED_ERROR = "unexpected_error"


class ModelFailedError(Exception):
    """The model gave no usable answer. The message can be shown in a gap."""

    def __init__(self, outcome: _Outcome, reason: str) -> None:
        super().__init__(f"The model failed: {reason}")
        self.outcome = outcome


def create_chat_model(base_url: str, name: str) -> ChatOllama:
    """Return the model with the settings that the limits in the design were measured with."""
    return ChatOllama(
        base_url=base_url,
        model=name,
        reasoning=False,
        temperature=0,
        num_ctx=_CONTEXT_TOKENS,
        num_predict=_LONGEST_ANSWER_TOKENS,
    )


class LanguageModel:
    """The local model. It answers one call at a time, and the other calls wait."""

    def __init__(self, chat: ChatOllama, time_limit_seconds: float = 120) -> None:
        self._chat = chat
        self._time_limit_seconds = time_limit_seconds
        self._turn = asyncio.Lock()

    async def ask[Answer: BaseModel](
        self, instructions: str, data: str, answer_type: type[Answer], schema: dict[str, Any]
    ) -> Answer:
        """Return an answer that follows the schema. Raises ModelFailedError.

        Text that others wrote belongs in the data, never in the instructions.
        """
        described_schema = f"Answer with JSON that matches this schema:\n{json.dumps(schema)}"
        messages: list[BaseMessage] = [
            SystemMessage(f"{instructions}\n\n{described_schema}"),
            HumanMessage(data),
        ]
        queued_at = time.perf_counter()
        async with self._turn:
            waited_seconds = time.perf_counter() - queued_at
            with _logging_call(waited_seconds) as usage:
                reply = await self._send(messages, schema)
                usage.record(reply)
                return _read_answer(reply, answer_type)

    async def _send(self, messages: list[BaseMessage], schema: dict[str, Any]) -> AIMessage:
        try:
            # Starts when the call has its turn, so that waiting is never a failure.
            async with asyncio.timeout(self._time_limit_seconds):
                return await self._chat.ainvoke(messages, format=schema)
        except TimeoutError:
            reason = f"it gave no answer within {self._time_limit_seconds} seconds"
            raise ModelFailedError(_Outcome.TIMED_OUT, reason) from None
        except (httpx.HTTPError, ollama.ResponseError, ValueError) as error:
            # Not the error's own message, because it can contain the address.
            logger.warning("model could not be used", error=type(error).__name__)
            reason = "it could not be reached or refused the request"
            raise ModelFailedError(_Outcome.UNAVAILABLE, reason) from None


def _read_answer[Answer: BaseModel](reply: AIMessage, answer_type: type[Answer]) -> Answer:
    # Checked first, because an answer can be cut off and still be complete JSON.
    was_cut_off = reply.response_metadata.get("done_reason") == "length"
    if was_cut_off:
        raise ModelFailedError(_Outcome.CUT_OFF, "its answer was cut off")
    try:
        return answer_type.model_validate_json(reply.text)
    except ValidationError:
        raise ModelFailedError(_Outcome.MALFORMED, "its answer was malformed") from None


@dataclass
class _TokenUsage:
    """Stays empty if the model gave no answer."""

    input_tokens: int | None = None
    output_tokens: int | None = None

    def record(self, reply: AIMessage) -> None:
        if reply.usage_metadata is None:
            return
        self.input_tokens = reply.usage_metadata["input_tokens"]
        self.output_tokens = reply.usage_metadata["output_tokens"]


@contextmanager
def _logging_call(waited_seconds: float) -> Generator[_TokenUsage]:
    """Log one entry about a call, without its prompt and its answer."""
    started_at = time.perf_counter()
    usage = _TokenUsage()
    outcome = _Outcome.UNEXPECTED_ERROR
    try:
        yield usage
        outcome = _Outcome.ANSWERED
    except ModelFailedError as error:
        outcome = error.outcome
        raise
    except asyncio.CancelledError:
        outcome = _Outcome.CANCELLED
        raise
    finally:
        elapsed_seconds = time.perf_counter() - started_at
        logger.info(
            "model call finished",
            outcome=outcome,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            waited_ms=round(waited_seconds * 1000),
            duration_ms=round(elapsed_seconds * 1000),
        )
