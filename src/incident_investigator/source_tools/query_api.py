"""Sends a query to Loki or Prometheus, which wrap their results in the same way."""

from typing import TYPE_CHECKING

from pydantic import BaseModel

if TYPE_CHECKING:
    from collections.abc import Mapping

    import httpx2


class _Data[Item: BaseModel](BaseModel):
    result: list[Item]


class Answer[Item: BaseModel](BaseModel):
    """What both sources send back, around the items that a query found."""

    data: _Data[Item]


async def fetch_results[Item: BaseModel](
    source: httpx2.AsyncClient,
    path: str,
    parameters: Mapping[str, str | int],
    answer_type: type[Answer[Item]],
) -> list[Item]:
    """Return the items a query found. Raises an error if the source refuses it."""
    response = await source.get(path, params=parameters)
    response.raise_for_status()
    answer = answer_type.model_validate_json(response.content)
    return answer.data.result
