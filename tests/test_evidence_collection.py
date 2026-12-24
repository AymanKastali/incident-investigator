from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from incident_investigator.evidence import Evidence
from incident_investigator.investigation.evidence_collection import EvidenceCollection, Query
from incident_investigator.investigation.prompts import EvidenceText
from incident_investigator.investigation.source_client import (
    CheckedAnswer,
    SourceTools,
    ToolFailedError,
)
from incident_investigator.investigation.state import Gap, GapKind

pytestmark = pytest.mark.anyio

INVESTIGATION = uuid4()
SEARCH = Query("search_logs", {"service": "payments", "level": None, "text": "searched words"})
STATUS = Query("get_provider_status", {})


class FakeSourceTools(SourceTools):
    """Gives the prepared answers in order, and raises the ones that are errors."""

    def __init__(self, *answers):
        self._answers = iter(answers)

    async def call(self, tool, arguments):  # noqa: ARG002 - the answers are prepared
        answer = next(self._answers)
        if isinstance(answer, Exception):
            raise answer
        return answer


def _collect(sessions, *answers):
    return EvidenceCollection(FakeSourceTools(*answers), sessions, INVESTIGATION)


async def _saved_evidence(sessions):
    async with sessions() as session:
        return (await session.scalars(select(Evidence).order_by(Evidence.id))).all()


def _source_gap(text, service="payments"):
    return Gap(kind=GapKind.SOURCE_NOT_CHECKED, text=text, service=service)


async def test_an_answer_is_saved_as_evidence(sessions):
    collection = _collect(sessions, CheckedAnswer("the exact\n text", []))

    await collection.run(SEARCH)

    (saved,) = await _saved_evidence(sessions)
    assert (saved.investigation_id, saved.tool) == (INVESTIGATION, "search_logs")
    assert saved.arguments == SEARCH.arguments
    assert saved.content == "the exact\n text"
    assert collection.evidence == [EvidenceText(f"E{saved.id}", "search_logs", "the exact\n text")]
    assert collection.gaps == []


@pytest.mark.parametrize(
    ("query", "gap"),
    [
        (SEARCH, _source_gap("search_logs of payments: Could not check it")),
        (STATUS, _source_gap("get_provider_status: Could not check it", service=None)),
    ],
)
async def test_a_failed_tool_is_a_gap(sessions, query, gap):
    collection = _collect(sessions, ToolFailedError("Could not check it"))

    await collection.run(query)

    assert collection.gaps == [gap]
    assert collection.evidence == []
    assert await _saved_evidence(sessions) == []


async def test_missing_data_is_a_gap_and_the_text_is_kept(sessions):
    collection = _collect(sessions, CheckedAnswer("text", ["no lines early", "no lines late"]))

    await collection.run(SEARCH)

    assert collection.gaps == [_source_gap("no lines early"), _source_gap("no lines late")]
    assert len(collection.evidence) == 1


async def test_unknown_missing_data_is_a_gap_and_the_text_is_kept(sessions):
    collection = _collect(sessions, CheckedAnswer("text", None))

    await collection.run(SEARCH)

    text = "search_logs of payments: missing data could not be ruled out"
    assert collection.gaps == [_source_gap(text)]
    assert len(collection.evidence) == 1


@pytest.mark.parametrize(("query", "service"), [(SEARCH, "payments"), (STATUS, None)])
@pytest.mark.parametrize(
    "answer",
    [
        ToolFailedError("Could not check it"),
        CheckedAnswer("x" * 10_001, []),
        CheckedAnswer("text", None),
        CheckedAnswer("text", ["no lines"]),
    ],
    ids=["failed tool", "too long", "unknown missing data", "missing data"],
)
async def test_a_gap_names_the_service_of_its_query(sessions, query, service, answer):
    collection = _collect(sessions, answer)

    await collection.run(query)

    (gap,) = collection.gaps
    assert gap.service == service


async def test_the_same_silence_is_one_gap(sessions):
    answer = CheckedAnswer("text", ["no lines"])
    collection = _collect(sessions, answer, answer)

    await collection.run(SEARCH)
    await collection.run(SEARCH)

    assert collection.gaps == [_source_gap("no lines")]


async def test_a_failed_extra_search_has_its_own_kind(sessions):
    collection = _collect(sessions, ToolFailedError("Could not check it"), CheckedAnswer("x", None))
    extra_search = Query(SEARCH.tool, SEARCH.arguments, GapKind.EXTRA_SEARCH_FAILED)

    await collection.run(extra_search)
    await collection.run(extra_search)

    assert [gap.kind for gap in collection.gaps] == [GapKind.EXTRA_SEARCH_FAILED] * 2
    assert not any("searched words" in gap.text for gap in collection.gaps)


async def test_what_does_not_fit_is_a_gap(sessions):
    lengths = [6000, 5000, 3000]
    collection = _collect(sessions, *[CheckedAnswer("x" * length, []) for length in lengths])
    for _ in lengths:
        await collection.run(SEARCH)

    assert [len(evidence.content) for evidence in collection.evidence] == [6000, 3000]
    text = "search_logs of payments: the result was too long for the model to read"
    assert collection.gaps == [_source_gap(text)]


@pytest.mark.parametrize(("length", "fits"), [(10_000, True), (10_001, False)])
async def test_the_budget_is_10_000_characters(sessions, length, fits):
    collection = _collect(sessions, CheckedAnswer("x" * length, []))
    await collection.run(STATUS)

    assert bool(collection.evidence) is fits
    assert bool(collection.gaps) is not fits


async def test_a_failure_to_save_is_raised(sessions):
    async with sessions() as session:
        await (await session.connection()).exec_driver_sql("DROP TABLE evidence")
        await session.commit()
    collection = _collect(sessions, CheckedAnswer("text", []))

    with pytest.raises(SQLAlchemyError):
        await collection.run(SEARCH)


async def test_an_extra_search_that_does_not_fit_has_its_own_kind(sessions):
    collection = _collect(sessions, CheckedAnswer("x" * 10_001, []))
    await collection.run(Query(SEARCH.tool, SEARCH.arguments, GapKind.EXTRA_SEARCH_FAILED))

    assert collection.evidence == []
    assert [gap.kind for gap in collection.gaps] == [GapKind.EXTRA_SEARCH_FAILED]
