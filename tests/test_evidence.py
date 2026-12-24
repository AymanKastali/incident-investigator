from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from incident_investigator.evidence import find_evidence, save_evidence

pytestmark = pytest.mark.anyio

INVESTIGATION = uuid4()


@pytest.fixture
async def sessions(migrated_database_url):
    engine = create_async_engine(migrated_database_url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def test_saved_text_comes_back_unchanged(sessions):
    content = "first line\n  \"quoted\" 'text'\ncafé 😀\n"
    arguments = {"service": "payments", "level": None}

    saved = await save_evidence(sessions, INVESTIGATION, "search_logs", arguments, content)

    found = await find_evidence(sessions, INVESTIGATION, saved.id)
    assert found is not None
    assert found.content == content
    assert found.tool == "search_logs"
    assert found.arguments == arguments
    assert found.collected_at.tzinfo is not None


async def test_another_investigation_cannot_read_it(sessions):
    saved = await save_evidence(sessions, INVESTIGATION, "list_deploys", {}, "text")

    assert await find_evidence(sessions, uuid4(), saved.id) is None


async def test_saving_twice_gives_two_ids(sessions):
    first = await save_evidence(sessions, INVESTIGATION, "list_deploys", {}, "text")
    second = await save_evidence(sessions, INVESTIGATION, "list_deploys", {}, "text")

    assert first.id != second.id
    assert await find_evidence(sessions, INVESTIGATION, first.id) is not None
    assert await find_evidence(sessions, INVESTIGATION, second.id) is not None


async def test_removes_secrets_from_the_arguments(sessions):
    arguments = {"text": "password=abc", "level": None}

    saved = await save_evidence(sessions, INVESTIGATION, "search_logs", arguments, "text")

    found = await find_evidence(sessions, INVESTIGATION, saved.id)
    assert found is not None
    assert found.arguments == {"text": "password=[secret removed]", "level": None}


@pytest.mark.parametrize("evidence_id", [999, 0, -1, 10**30, -(10**30)])
async def test_an_id_that_does_not_exist_finds_nothing(sessions, evidence_id):
    assert await find_evidence(sessions, INVESTIGATION, evidence_id) is None
