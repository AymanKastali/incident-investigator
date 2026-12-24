import asyncio
import json
import sys

import httpx
import pytest
import structlog
from pydantic import BaseModel, Field

from incident_investigator.investigation.language_model import ModelFailedError
from incident_investigator.json_logging import configure_logging

pytestmark = pytest.mark.anyio


class Answer(BaseModel):
    word: str = Field(max_length=10)


SCHEMA = Answer.model_json_schema()
VALID = '{"word": "yes"}'


async def _ask(model):
    return await model.ask("The instructions.", "The data.", Answer, SCHEMA)


async def _failure(model):
    with pytest.raises(ModelFailedError) as caught:
        await _ask(model)
    return str(caught.value)


async def test_sends_the_agreed_settings(ollama):
    ollama.answer = lambda _body: VALID

    await _ask(ollama.language_model())

    (body,) = ollama.bodies
    assert body["think"] is False
    assert body["format"] == SCHEMA
    settings = {name: body["options"][name] for name in ("temperature", "num_ctx", "num_predict")}
    assert settings == {"temperature": 0, "num_ctx": 8192, "num_predict": 2048}
    system, user = body["messages"]
    assert (system["role"], user["role"]) == ("system", "user")
    assert system["content"] == (
        "The instructions.\n\nAnswer with JSON that matches this schema:\n" + json.dumps(SCHEMA)
    )
    assert user["content"] == "The data."


async def test_returns_a_validated_answer(ollama):
    ollama.answer = lambda _body: VALID

    assert await _ask(ollama.language_model()) == Answer(word="yes")


async def test_a_cut_off_answer_fails(ollama):
    ollama.answer = lambda _body: ollama.reply(VALID, done_reason="length")

    message = await _failure(ollama.language_model())

    assert message == "The model failed: its answer was cut off"


@pytest.mark.parametrize("text", ["yes", '{"word": "ye', "", '{"word": "longer than ten"}'])
async def test_a_malformed_answer_fails(ollama, text):
    ollama.answer = lambda _body: text

    message = await _failure(ollama.language_model())

    assert message == "The model failed: its answer was malformed"


def _refuse_connection(_body):
    message = "no connection to http://ollama:11434"
    raise httpx.ConnectError(message)


def _refuse_request(_body):
    return httpx.Response(400, json={"error": "bad request at http://ollama:11434"})


@pytest.mark.parametrize("answer", [_refuse_connection, _refuse_request])
async def test_an_unavailable_model_fails(ollama, answer):
    ollama.answer = answer

    message = await _failure(ollama.language_model())

    assert message == "The model failed: it could not be reached or refused the request"


async def test_a_slow_model_fails(ollama):
    ollama.answer = lambda _body: asyncio.sleep(60)

    message = await _failure(ollama.language_model(time_limit_seconds=0.1))

    assert message == "The model failed: it gave no answer within 0.1 seconds"


async def test_waiting_for_a_turn_is_not_a_failure(ollama):
    running = 0
    most_at_once = 0

    async def answer_slowly(_body):
        nonlocal running, most_at_once
        running += 1
        most_at_once = max(most_at_once, running)
        await asyncio.sleep(0.2)
        running -= 1
        return VALID

    ollama.answer = answer_slowly
    model = ollama.language_model(time_limit_seconds=0.3)

    answers = await asyncio.gather(*[_ask(model) for _ in range(3)])

    assert answers == [Answer(word="yes")] * 3
    assert most_at_once == 1


async def test_a_failed_call_frees_the_turn(ollama):
    model = ollama.language_model()
    ollama.answer = _refuse_connection
    await _failure(model)

    ollama.answer = lambda _body: VALID

    assert await _ask(model) == Answer(word="yes")


async def test_logs_each_call_without_its_content(ollama, capsys):
    configure_logging(sys.stdout)
    ollama.answer = lambda _body: VALID

    with structlog.contextvars.bound_contextvars(investigation_id="the-id", step="logs"):
        await _ask(ollama.language_model())

    output = capsys.readouterr().out
    (entry,) = [json.loads(line) for line in output.splitlines()]
    assert entry.pop("timestamp")
    assert entry.pop("waited_ms") >= 0
    assert entry.pop("duration_ms") >= 0
    assert entry == {
        "event": "model call finished",
        "level": "info",
        "investigation_id": "the-id",
        "step": "logs",
        "outcome": "answered",
        "input_tokens": 100,
        "output_tokens": 20,
    }


async def test_logs_the_outcome_of_a_failed_call(ollama, capsys):
    configure_logging(sys.stdout)
    replies = iter(
        [ollama.reply(VALID, done_reason="length"), "yes", _refuse_request({}), asyncio.sleep(60)]
    )
    ollama.answer = lambda _body: next(replies)
    model = ollama.language_model(time_limit_seconds=0.5)

    for _ in range(4):
        await _failure(model)
    is_called = asyncio.Event()

    async def wait(_body):
        is_called.set()
        await asyncio.sleep(60)

    ollama.answer = wait
    call = asyncio.create_task(_ask(model))
    await is_called.wait()
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call

    entries = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    outcomes = [entry["outcome"] for entry in entries if entry["event"] == "model call finished"]
    assert outcomes == ["cut_off", "malformed", "unavailable", "timed_out", "cancelled"]
