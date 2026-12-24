"""What the investigator's HTTP services share: the port, the health path and the token check."""

import secrets
from http import HTTPStatus
from typing import TYPE_CHECKING

import uvicorn
from starlette.datastructures import Headers
from starlette.responses import Response

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Receive, Scope, Send

# The healthcheck in compose.yaml uses both.
HTTP_PORT = 8000
HEALTH_PATH = "/health"

_SHUTDOWN_TIMEOUT_SECONDS = 5


def create_server(app: ASGIApp) -> uvicorn.Server:
    """Build the server of a service. It logs through our own logging, and no requests."""
    server_config = uvicorn.Config(
        app,
        host="0.0.0.0",  # noqa: S104 - reachable from the other containers; no port is published
        port=HTTP_PORT,
        log_config=None,
        access_log=False,
        timeout_graceful_shutdown=_SHUTDOWN_TIMEOUT_SECONDS,
    )
    return uvicorn.Server(server_config)


class TokenCheck:
    """Middleware that answers 401 to a request without the token."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self._app = app
        self._expected_authorization = f"Bearer {token}".encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self._is_allowed(scope):
            await self._app(scope, receive, send)
            return
        refusal = Response(
            status_code=HTTPStatus.UNAUTHORIZED, headers={"WWW-Authenticate": "Bearer"}
        )
        await refusal(scope, receive, send)

    def _is_allowed(self, scope: Scope) -> bool:
        is_server_event = scope["type"] == "lifespan"
        # A server event has no path.
        is_health_check = scope.get("path") == HEALTH_PATH
        if is_server_event or is_health_check:
            return True
        authorization = Headers(scope=scope).get("authorization", "")
        # In bytes, because compare_digest refuses text that is not ASCII. Headers are Latin-1.
        return secrets.compare_digest(authorization.encode("latin-1"), self._expected_authorization)
