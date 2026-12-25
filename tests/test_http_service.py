import pytest
from starlette.applications import Starlette

from incident_investigator.http_service import TokenCheck, create_server

pytestmark = pytest.mark.anyio


async def test_a_refused_request_is_never_read():
    sent = []

    async def receive():
        pytest.fail("the request was read")

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "method": "POST", "path": "/alerts", "headers": []}
    await TokenCheck(Starlette(), "correct-token")(scope, receive, send)

    assert sent[0]["type"] == "http.response.start"
    assert sent[0]["status"] == 401


def test_the_server_does_not_log_requests():
    config = create_server(Starlette()).config

    assert (config.port, config.access_log, config.log_config) == (8000, False, None)
