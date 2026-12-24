"""Runs an investigation: a planner, four workers at once, a synthesizer, a judge, a reporter."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any

import structlog
from langgraph.graph import START, StateGraph
from sqlalchemy import func, select
from structlog.contextvars import bound_contextvars

from incident_investigator.investigation.judge import judge_conclusion
from incident_investigator.investigation.planner import make_plan
from incident_investigator.investigation.report import build_report
from incident_investigator.investigation.report_storage import save_or_return_first_report
from incident_investigator.investigation.state import (
    Alert,
    InvestigatedAlert,
    InvestigationState,
    LikelyCause,
    Worker,
    get_finished_report,
    validate_state,
)
from incident_investigator.investigation.synthesizer import draw_conclusion
from incident_investigator.investigation.workers import Assignment, investigate
from incident_investigator.json_logging import log_error_type
from incident_investigator.source_tools.outside_text import clean_outside_text
from incident_investigator.source_tools.period import Period

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from contextlib import AbstractContextManager
    from uuid import UUID

    from langchain_core.runnables import RunnableConfig
    from langgraph.checkpoint.base import BaseCheckpointSaver
    from langgraph.graph.state import CompiledStateGraph

    from incident_investigator.evidence import Sessions
    from incident_investigator.investigation.state import Inconclusive, Report
    from incident_investigator.investigation.workers import Dependencies

_TIME_AROUND_ALERT = timedelta(minutes=15)
_PLANNER = "planner"
_SYNTHESIZER = "synthesizer"
_JUDGE = "judge"
_REPORTER = "reporter"
# Any number, as long as nothing else in this database locks the same one.
_INVESTIGATION_LOCK = 7_310_001

logger = structlog.get_logger()


class InvestigationExistsError(Exception):
    """An investigation with this ID was started before."""

    def __init__(self, investigation_id: UUID) -> None:
        super().__init__(f"Investigation {investigation_id} exists already. Resume it instead")


class ReportFailedError(Exception):
    """There is no stored report. The details are only in the log."""

    def __init__(self) -> None:
        super().__init__("The report could not be written or saved")


class Investigator:
    """Starts and resumes investigations. Each one is saved after every step.

    Only one runs at a time, across all processes, because they share one GPU. Others wait.
    """

    def __init__(self, dependencies: Dependencies, checkpointer: BaseCheckpointSaver) -> None:
        self._dependencies = dependencies
        self._graph = self._build_graph(checkpointer)

    async def start(self, investigation_id: UUID, alert: Alert) -> Report:
        """Investigate an alert.

        Raises InvestigationExistsError for an ID that was used before, because the new results
        would be added to the old ones. Raises PlanningFailedError if there is no plan, and
        ReportFailedError if the report was not stored. Raises ValueError for an alert that starts
        too far in the future.
        """
        async with _only_one_at_a_time(self._dependencies.sessions):
            saved = await self._graph.aget_state(_config(investigation_id))
            if saved.values:
                raise InvestigationExistsError(investigation_id)
            # After the wait, so that the period does not end before the investigation starts.
            period = incident_period(alert.started_at, now=datetime.now(UTC))
            first_state = InvestigationState(
                investigation_id=investigation_id,
                alert=_clean_alert(alert),
                incident_period=period,
                results=[],
            )
            return await self._run(investigation_id, first_state)

    async def resume(self, investigation_id: UUID) -> Report:
        """Continue after the last saved step. Raises InvalidStateError if nothing was saved."""
        async with _only_one_at_a_time(self._dependencies.sessions):
            saved = await self._graph.aget_state(_config(investigation_id))
            validate_state(saved.values)
            return await self._run(investigation_id, None)

    async def _run(self, investigation_id: UUID, first_state: InvestigationState | None) -> Report:
        """Run what is left. Without a first state, LangGraph continues the saved run."""
        # "sync" saves each step before the next one starts, so a crash loses only running steps.
        final_state = await self._graph.ainvoke(
            first_state, _config(investigation_id), durability="sync"
        )
        return get_finished_report(validate_state(final_state))

    def _build_graph(self, checkpointer: BaseCheckpointSaver) -> CompiledStateGraph:
        # ty does not accept a TypedDict as one of the state types that LangGraph allows.
        graph = StateGraph(InvestigationState)  # ty: ignore[invalid-argument-type]
        graph.add_node(_PLANNER, self._plan)
        graph.add_edge(START, _PLANNER)
        for worker in Worker:
            graph.add_node(worker.value, partial(self._investigate, worker))
            graph.add_edge(_PLANNER, worker.value)
        graph.add_node(_SYNTHESIZER, self._draw_conclusion)
        # One edge from all four, so that it waits for the last of them and runs once.
        graph.add_edge([worker.value for worker in Worker], _SYNTHESIZER)
        graph.add_node(_JUDGE, self._judge)
        graph.add_edge(_SYNTHESIZER, _JUDGE)
        graph.add_node(_REPORTER, self._report)
        graph.add_edge(_JUDGE, _REPORTER)
        return graph.compile(checkpointer=checkpointer)

    async def _plan(self, state: InvestigationState) -> dict[str, Any]:
        with _log_context(state, _PLANNER):
            plan = await make_plan(self._dependencies.model, state["alert"])
        return {"plan": plan}

    async def _investigate(self, worker: Worker, state: InvestigationState) -> dict[str, Any]:
        assignment = Assignment(
            investigation_id=state["investigation_id"],
            worker=worker,
            alert=state["alert"],
            incident_period=state["incident_period"],
            question=state["plan"].questions[worker],
        )
        with _log_context(state, worker.value):
            result = await investigate(assignment, self._dependencies)
        return {"results": [result]}

    async def _draw_conclusion(self, state: InvestigationState) -> dict[str, Any]:
        with _log_context(state, _SYNTHESIZER):
            conclusion = await draw_conclusion(
                self._dependencies.model, state["alert"], state["results"]
            )
        return {"conclusion": conclusion}

    async def _judge(self, state: InvestigationState) -> dict[str, Any]:
        with _log_context(state, _JUDGE):
            conclusion = await judge_conclusion(
                self._dependencies,
                _investigated_alert(state),
                state["conclusion"],
            )
        return {"conclusion": conclusion}

    async def _report(self, state: InvestigationState) -> dict[str, Any]:
        with _log_context(state, _REPORTER):
            report = await self._build_and_save_report(state)
            _log_report(report)
        return {"report": report}

    async def _build_and_save_report(self, state: InvestigationState) -> Report:
        """Raises ReportFailedError, whatever went wrong."""
        try:
            report = build_report(_investigated_alert(state), state["conclusion"])
            return await save_or_return_first_report(self._dependencies.sessions, report)
        except Exception as error:  # noqa: BLE001 - it must not leave the node, whatever it is
            log_error_type(logger, "report failed", error)
            # Without the cause, because LangGraph saves an error that leaves a step word for word.
            raise ReportFailedError from None


@asynccontextmanager
async def _only_one_at_a_time(sessions: Sessions) -> AsyncGenerator[None]:
    """Wait for the lock and hold it. PostgreSQL releases it even if this process dies."""
    async with sessions() as session, session.begin():
        await session.execute(select(func.pg_advisory_xact_lock(_INVESTIGATION_LOCK)))
        yield


def _investigated_alert(state: InvestigationState) -> InvestigatedAlert:
    return InvestigatedAlert(state["investigation_id"], state["alert"], state["results"])


def _log_report(report: Report) -> None:
    """Log what a report concludes, without anything it quotes."""
    logger.info(
        "report saved",
        **_summarize(report.outcome),
        findings=report.finding_count,
        gaps=len(report.gaps),
    )


def _summarize(outcome: LikelyCause | Inconclusive) -> dict[str, str | None]:
    if isinstance(outcome, LikelyCause):
        return {
            "outcome": "likely_cause",
            "category": outcome.cause.category,
            "component": outcome.cause.component,
            "confidence": outcome.confidence,
            "reason": None,
        }
    cause = outcome.unconfirmed_cause
    return {
        "outcome": "inconclusive",
        "category": None if cause is None else cause.category,
        "component": None if cause is None else cause.component,
        "confidence": None,
        "reason": outcome.reason,
    }


def _log_context(state: InvestigationState, step: str) -> AbstractContextManager[None]:
    """Name the investigation and the step in every log line."""
    return bound_contextvars(investigation_id=str(state["investigation_id"]), step=step)


def incident_period(started_at: datetime, now: datetime) -> Period:
    """Return the time around the start of an alert, without the part that is still to come.

    Raises ValueError for an alert so far in the future that nothing is left.
    """
    utc_start = started_at.astimezone(UTC)
    start = utc_start - _TIME_AROUND_ALERT
    end = min(utc_start + _TIME_AROUND_ALERT, now.astimezone(UTC))
    if start >= end:
        message = "the alert starts too far in the future"
        raise ValueError(message)
    return Period(start, end)


def _config(investigation_id: UUID) -> RunnableConfig:
    return {"configurable": {"thread_id": str(investigation_id)}}


def _clean_alert(alert: Alert) -> Alert:
    return Alert(
        name=clean_outside_text(alert.name),
        service=clean_outside_text(alert.service),
        summary=clean_outside_text(alert.summary),
        started_at=alert.started_at,
    )
