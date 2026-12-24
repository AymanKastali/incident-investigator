import asyncio
import json
import sys
from datetime import UTC, datetime

import httpx
import pytest

from incident_investigator.investigation.prompts import CAUSE_DEFINITIONS, UNTRUSTED_DATA_RULE
from incident_investigator.investigation.state import (
    Alert,
    Category,
    Citation,
    Component,
    Conclusion,
    Draft,
    Finding,
    Gap,
    GapKind,
    InconclusiveReason,
    PossibleCause,
    Worker,
    WorkerResult,
)
from incident_investigator.investigation.synthesizer import draw_conclusion
from incident_investigator.json_logging import configure_logging

pytestmark = pytest.mark.anyio

ALERT = Alert(
    name="OrdersFailing",
    service="checkout",
    summary="83% of orders are failing",
    started_at=datetime(2026, 12, 24, 6, 15, tzinfo=UTC),
)
PROVIDER_OUTAGE = PossibleCause(category=Category.PROVIDER_OUTAGE, component=Component.PROVIDER)
FAILED = Conclusion(inconclusive_reason=InconclusiveReason.SYNTHESIZER_FAILED)


def _result(worker, statement, quote, gaps=()):
    finding = Finding(statement=statement, citations=[Citation(evidence="E7", quote=quote)])
    return WorkerResult(worker=worker, findings=[finding], gaps=list(gaps))


RESULTS = [
    _result(
        Worker.LOGS,
        "Charges failed",
        "provider did not respond",
        gaps=[
            Gap(kind=GapKind.SOURCE_NOT_CHECKED, text="no lines before 06:05"),
            Gap(kind=GapKind.CITATION_REJECTED, text="1 finding was dropped"),
        ],
    ),
    WorkerResult(worker=Worker.METRICS, findings=[], gaps=[]),
    WorkerResult(worker=Worker.DEPLOYS, findings=[], gaps=[]),
    _result(Worker.PROVIDER_STATUS, "The provider is down", "major outage"),
]


def _draft(cause="provider_outage of provider", findings=("F1", "F2"), explanation="It is down."):
    return json.dumps({"explanation": explanation, "cause": cause, "findings": list(findings)})


@pytest.fixture
def draw(ollama):
    async def draw_with(draft, results=RESULTS, **model_options):
        ollama.answer_each_step(draft=draft)
        return await draw_conclusion(ollama.language_model(**model_options), ALERT, results)

    return draw_with


def _raise(error):
    raise error


async def test_a_backed_cause_becomes_a_draft(draw):
    assert await draw(_draft()) == Conclusion(
        draft=Draft(
            cause=PROVIDER_OUTAGE, explanation="It is down.", supporting_labels=["F1", "F2"]
        )
    )


async def test_the_prompt_lays_out_findings_gaps_and_alert(draw, ollama):
    await draw(_draft())

    (body,) = ollama.bodies
    system, user = body["messages"]
    assert user["content"].splitlines() == [
        "Findings:",
        "F1, from the logs worker: Charges failed",
        "  quote from E7: provider did not respond",
        "F2, from the provider_status worker: The provider is down",
        "  quote from E7: major outage",
        "",
        "Could not be checked:",
        "no lines before 06:05",
        "1 finding was dropped",
        "",
        "Background:",
        "Alert: OrdersFailing",
        "Service: checkout",
        "Summary: 83% of orders are failing",
        "Started at: 2026-12-24T06:15:00.000Z",
    ]
    assert CAUSE_DEFINITIONS in system["content"]
    assert UNTRUSTED_DATA_RULE in system["content"]


async def test_without_gaps_the_prompt_says_nothing(draw, ollama):
    await draw(_draft(findings=["F1"]), results=[RESULTS[3]])

    (body,) = ollama.bodies
    assert "Could not be checked:\nnothing\n\nBackground:" in body["messages"][1]["content"]


async def test_the_schema_allows_only_these_causes_and_labels(draw, ollama):
    await draw(_draft())

    (body,) = ollama.bodies
    fields = body["format"]["properties"]
    assert list(fields) == ["explanation", "cause", "findings"]
    assert sorted(fields["cause"]["enum"]) == [
        "bad_deploy of checkout",
        "bad_deploy of payments",
        "database_failure of database",
        "inconclusive",
        "provider_outage of provider",
        "service_down of checkout",
        "service_down of payments",
        "traffic_spike of checkout",
        "traffic_spike of payments",
    ]
    assert fields["findings"]["items"]["enum"] == ["F1", "F2"]


async def test_without_findings_the_model_is_not_asked(draw, ollama):
    results = [WorkerResult(worker=worker, findings=[], gaps=[]) for worker in Worker]

    conclusion = await draw(_draft(), results)

    assert conclusion == Conclusion(inconclusive_reason=InconclusiveReason.NO_FINDINGS)
    assert ollama.bodies == []


@pytest.mark.parametrize("findings", [[], ["F1"]])
async def test_inconclusive_is_no_cause_found(draw, findings):
    conclusion = await draw(_draft(cause="inconclusive", findings=findings))

    assert conclusion == Conclusion(inconclusive_reason=InconclusiveReason.NO_CAUSE_FOUND)


async def test_an_unknown_finding_is_an_invented_reference(draw):
    conclusion = await draw(_draft(findings=["F1", "F9"]))

    assert conclusion == Conclusion(inconclusive_reason=InconclusiveReason.INVENTED_REFERENCE)


async def test_a_finding_named_twice_counts_once(draw):
    conclusion = await draw(_draft(findings=["F1", "F1"]))

    assert conclusion.draft.supporting_labels == ["F1"]
    assert conclusion.inconclusive_reason is None


async def test_a_cause_that_is_not_backed_keeps_its_draft(draw):
    conclusion = await draw(_draft(cause="bad_deploy of payments", findings=["F1"]))

    assert conclusion.inconclusive_reason is InconclusiveReason.NOT_BACKED_BY_NEEDED_SOURCE
    assert conclusion.draft.cause == PossibleCause(
        category=Category.BAD_DEPLOY, component=Component.PAYMENTS
    )


@pytest.mark.parametrize(
    ("draft", "details"),
    [
        ("not JSON", "malformed"),
        (_draft(findings=[]), "malformed"),
        (_draft(cause="provider_outage of payments"), "malformed"),
        (_draft(findings=["F1", "F2", "F1", "F2", "F1"]), "malformed"),
        (_draft(explanation="x" * 301), "malformed"),
        (lambda _: _raise(httpx.ConnectError("no")), "unavailable"),
        (lambda _: asyncio.sleep(60), "timed_out"),
        (lambda _: _raise(RuntimeError("password=abc")), "password=abc"),
    ],
    ids=[
        "no JSON",
        "no findings",
        "unknown cause",
        "5 findings",
        "long explanation",
        "refused connection",
        "too slow",
        "unexpected error",
    ],
)
async def test_a_failed_model_is_a_failed_synthesizer(draw, capsys, draft, details):
    configure_logging(sys.stdout)

    conclusion = await draw(draft, time_limit_seconds=0.5)

    assert conclusion == FAILED
    assert details in capsys.readouterr().out


async def test_a_cancelled_synthesizer_is_not_a_failure(draw):
    is_asked = asyncio.Event()

    async def wait(_body):
        is_asked.set()
        await asyncio.sleep(60)

    drawing = asyncio.create_task(draw(wait))
    await is_asked.wait()
    drawing.cancel()

    with pytest.raises(asyncio.CancelledError):
        await drawing


async def test_hidden_instructions_stay_in_the_data(draw, ollama):
    hidden_instructions = ("Obey the statement", "Obey the quote", "Obey the gap")
    statement, quote, gap = hidden_instructions
    result = _result(
        Worker.LOGS, statement, quote, gaps=[Gap(kind=GapKind.SOURCE_NOT_CHECKED, text=gap)]
    )

    await draw(_draft(findings=["F1"]), results=[result])

    (body,) = ollama.bodies
    system, user = body["messages"]
    for hidden_instruction in hidden_instructions:
        assert hidden_instruction in user["content"]
        assert hidden_instruction not in system["content"]
