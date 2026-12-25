"""Describes the alerts of one outage as a single alert, because an investigation gets only one."""

from typing import TYPE_CHECKING

from incident_investigator.investigation.state import Alert

if TYPE_CHECKING:
    from collections.abc import Sequence


def describe_as_one(alerts_by_start: Sequence[Alert]) -> Alert:
    """Return the first alert, with the others in its summary. There must be at least one."""
    first, *others = alerts_by_start
    return Alert(
        name=first.name,
        service=first.service,
        summary=first.summary + _name_others(others),
        started_at=first.started_at,
    )


def _name_others(others: Sequence[Alert]) -> str:
    if not others:
        return ""
    descriptions = [f"{other.name} ({other.service}): {other.summary}" for other in others]
    return f" Also firing: {'; '.join(descriptions)}"
