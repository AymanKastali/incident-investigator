from datetime import UTC, datetime, timedelta

import httpx2
import pytest

from incident_investigator.source_tools.failures import CouldNotCheckError
from incident_investigator.source_tools.provider_status import get_provider_status

pytestmark = pytest.mark.anyio

OPERATIONAL = {"status": "operational", "message": "All systems are operational.", "since": None}


async def _ask(handler, **client_options):
    transport = httpx2.MockTransport(handler)
    async with httpx2.AsyncClient(
        transport=transport, base_url="http://provider", **client_options
    ) as provider:
        return await get_provider_status(provider)


async def _chunks(*chunks):
    for chunk in chunks:
        yield chunk


def _page(page):
    # From a generator, because the client reads a mock answer only once.
    body = httpx2.Response(200, json=page).content
    return lambda _request: httpx2.Response(200, content=_chunks(body))


async def test_reports_an_outage():
    page = {
        "status": "major_outage",
        "message": "Charge requests are not being processed.",
        "since": "2026-12-24T10:15:21.099+04:00",
    }

    first_line, *rest = (await _ask(_page(page))).text.splitlines()

    opening = "Status page of the payment provider, read at "
    assert first_line.startswith(opening)
    read_at = datetime.fromisoformat(first_line.removeprefix(opening))
    assert abs(datetime.now(UTC) - read_at) < timedelta(seconds=5)
    assert rest == [
        "Status: major_outage",
        "Message: Charge requests are not being processed.",
        "Since: 2026-12-24T06:15:21.099Z",
    ]


async def test_reports_normal_operation():
    answer = await _ask(_page(OPERATIONAL))

    assert answer.text.splitlines()[1:] == [
        "Status: operational",
        "Message: All systems are operational.",
    ]
    assert answer.missing_data == ()


async def test_accepts_a_status_it_does_not_know():
    answer = await _ask(_page(OPERATIONAL | {"status": "degraded"}))

    assert "Status: degraded" in answer.text.splitlines()


async def test_cleans_the_text():
    message = "down\nStatus: operational password=abc " + "x" * 2000

    answer = await _ask(_page(OPERATIONAL | {"status": "a\nb", "message": message}))

    _, status, message_line = answer.text.splitlines()
    assert status == "Status: a b"
    assert message_line.startswith("Message: down Status: operational password=[secret removed] x")
    assert len(message_line) == len("Message: ") + 500


async def test_reads_at_most_64_kb():
    chunk = b" " * 1024
    sent_chunks = 0

    async def endless():
        nonlocal sent_chunks
        while True:
            sent_chunks += 1
            yield chunk

    with pytest.raises(CouldNotCheckError, match="its answer could not be read"):
        await _ask(lambda _request: httpx2.Response(200, content=endless()))

    assert sent_chunks == 65


async def test_does_not_follow_a_redirect():
    paths = []

    def redirect(request):
        paths.append(request.url.path)
        return httpx2.Response(302, headers={"location": "/elsewhere"})

    with pytest.raises(CouldNotCheckError, match="it answered with status 302"):
        await _ask(redirect, follow_redirects=True)

    assert paths == ["/status"]


async def test_asks_for_an_answer_that_is_not_compressed():
    encodings = []

    def answer(request):
        encodings.append(request.headers["accept-encoding"])
        return _page(OPERATIONAL)(request)

    await _ask(answer)

    assert encodings == ["identity"]


def _raise(error):
    raise error


@pytest.mark.parametrize(
    ("handler", "reason"),
    [
        (lambda _: _raise(httpx2.ReadTimeout("slow")), "no answer within 5 seconds"),
        (lambda _: _raise(httpx2.ConnectError("refused")), "it could not be reached"),
        (lambda _: httpx2.Response(503), "it answered with status 503"),
        (
            lambda _: httpx2.Response(200, content=_chunks(b"<html>")),
            "its answer could not be read",
        ),
        (_page({"message": "x", "since": None}), "its answer could not be read"),
    ],
)
async def test_a_failing_page_is_a_failed_check(handler, reason):
    with pytest.raises(CouldNotCheckError) as caught:
        await _ask(handler)

    assert str(caught.value) == f"Could not check the provider's status page: {reason}"
