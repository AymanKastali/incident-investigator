from uuid import uuid4

import pytest

from incident_investigator.evidence import save_evidence
from incident_investigator.investigation.citations import (
    evidence_label,
    find_cited_evidence,
    is_citation_valid,
    is_quoted,
)
from incident_investigator.investigation.state import Citation

INVESTIGATION = uuid4()


@pytest.mark.parametrize(
    ("quote", "content"),
    [
        ("provider did not", "provider did not respond"),
        ("provider  did\nnot", "the provider did not respond"),
        ("provider did not", "the provider  did\nnot respond"),
        ('"provider did not"', "provider did not respond"),
        ("“provider did not”", "provider did not respond"),
        ("'provider did not'", "provider did not respond"),
        ("`provider did not`", "provider did not respond"),
        ('"event": "x y"', '{"event": "x y"}'),
        ("lines match.", "lines match."),
        ("5% failed", "5% failed"),
        ("200 lines", "1,200 lines and 200 lines"),
    ],
)
def test_finds_a_real_quote(quote, content):
    assert is_quoted(quote, content)


@pytest.mark.parametrize(
    ("quote", "content"),
    [
        ("200 lines", "1,200 lines"),
        ("0% failed", "100% failed"),
        ("5% failed", "0.5% failed"),
        ("failed 1", "failed 1.5"),
        ("provider did no", "provider did not"),
        ("rovider did not", "provider did not"),
        ("Provider did not", "provider did not"),
        ("provider did now", "provider did not"),
        ("0", "0"),
        ('"failed"', '"failed"'),
        ("", ""),
        ("", "provider did not"),
    ],
)
def test_refuses_a_quote_that_is_not_there(quote, content):
    assert not is_quoted(quote, content)


@pytest.mark.anyio
async def test_finds_the_evidence_by_its_label(sessions):
    saved = await save_evidence(sessions, INVESTIGATION, "list_deploys", {}, "payments 1.4.2")
    label = evidence_label(saved.id)

    assert label == f"E{saved.id}"
    citation = Citation(evidence=label, quote="payments 1.4.2")
    found = await find_cited_evidence(sessions, INVESTIGATION, citation)
    assert found is not None
    assert (found.id, found.content) == (saved.id, "payments 1.4.2")
    assert await find_cited_evidence(sessions, uuid4(), citation) is None
    assert await is_citation_valid(sessions, INVESTIGATION, citation)
    assert not await is_citation_valid(sessions, uuid4(), citation)
    changed = Citation(evidence=label, quote="payments 1.4.3")
    assert not await is_citation_valid(sessions, INVESTIGATION, changed)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "label",
    ["E999", "12", "E", "E-1", "e12", "E1_2", "E٣", "E" + "9" * 19, "E" + "1" * 5000],
    ids=lambda label: label[:8],
)
async def test_an_unknown_or_malformed_label_is_not_valid(sessions, label):
    citation = Citation(evidence=label, quote="payments 1.4.2")

    assert await find_cited_evidence(sessions, INVESTIGATION, citation) is None
    assert not await is_citation_valid(sessions, INVESTIGATION, citation)
