"""Reads the payment provider's status page."""

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from pydantic import AwareDatetime, BaseModel

from incident_investigator.source_tools.failures import UnreadableAnswerError, checking
from incident_investigator.source_tools.outside_text import clean_outside_text
from incident_investigator.source_tools.period import format_time
from incident_investigator.source_tools.tool_answer import ToolAnswer

if TYPE_CHECKING:
    import httpx2

_MAX_ANSWER_BYTES = 64 * 1024


class _StatusPage(BaseModel):
    # Any text, because a third party can add a status we do not know.
    status: str
    message: str
    since: AwareDatetime | None


async def get_provider_status(provider: httpx2.AsyncClient) -> ToolAnswer:
    """Describe what the status page says now."""
    async with checking("the provider's status page"):
        answer = await _read_answer(provider)
        page = _StatusPage.model_validate_json(answer)
    lines = [
        f"Status page of the payment provider, read at {format_time(datetime.now(UTC))}",
        f"Status: {clean_outside_text(page.status)}",
        f"Message: {clean_outside_text(page.message)}",
    ]
    if page.since is not None:
        lines.append(f"Since: {format_time(page.since)}")
    return ToolAnswer("\n".join(lines))


async def _read_answer(provider: httpx2.AsyncClient) -> bytes:
    """Read the page, but not more than a third party should need to send."""
    answer = bytearray()
    # Uncompressed and raw, so that a small compressed answer cannot grow in memory.
    async with provider.stream(
        "GET", "/status", headers={"Accept-Encoding": "identity"}, follow_redirects=False
    ) as response:
        response.raise_for_status()
        async for chunk in response.aiter_raw():
            answer += chunk
            if len(answer) > _MAX_ANSWER_BYTES:
                message = f"the status page is larger than {_MAX_ANSWER_BYTES} bytes"
                raise UnreadableAnswerError(message)
    return bytes(answer)
