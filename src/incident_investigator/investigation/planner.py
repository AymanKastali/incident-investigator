"""Plans an investigation: what may have caused the alert, and what each worker should ask."""

from typing import TYPE_CHECKING, Annotated

import structlog
from pydantic import BaseModel, Field

from incident_investigator.investigation.prompts import UNTRUSTED_DATA_RULE, describe_alert
from incident_investigator.investigation.state import Plan, PossibleCause, Worker
from incident_investigator.source_tools.outside_text import clean_outside_text

if TYPE_CHECKING:
    from incident_investigator.investigation.language_model import LanguageModel
    from incident_investigator.investigation.state import Alert

_MOST_POSSIBLE_CAUSES = 5

_INSTRUCTIONS = f"""\
You plan the investigation of an alert in a shop. Its services are checkout, which takes orders
and stores them in a database, and payments, which charges them through an outside provider. List 1
to {_MOST_POSSIBLE_CAUSES} possible causes, most likely first. \
The component of a cause is the part that is broken, not
the part that shows the symptom. Then write one question for each of four investigators, who can
only see: the logs of checkout and payments; their request metrics; the deploy history; the
provider's status page.
{UNTRUSTED_DATA_RULE}"""

logger = structlog.get_logger()


class PlanningFailedError(Exception):
    """There is no plan. The details are only in the log."""

    def __init__(self) -> None:
        super().__init__("The planner failed, so nothing was investigated")


async def make_plan(model: LanguageModel, alert: Alert) -> Plan:
    """Ask the model for a plan. Raises PlanningFailedError, whatever went wrong."""
    try:
        answer = await model.ask(
            _INSTRUCTIONS, describe_alert(alert), _PlannerAnswer, _PlannerAnswer.model_json_schema()
        )
    except Exception:
        logger.exception("planner failed")
        # Without the cause, because LangGraph saves an error that leaves a step word for word.
        raise PlanningFailedError from None
    return answer.to_plan()


type _Question = Annotated[str, Field(min_length=1, max_length=300)]


class _Questions(BaseModel):
    logs: _Question
    metrics: _Question
    deploys: _Question
    provider_status: _Question


# What the model must return. Not a docstring, because that would become part of the schema.
# The limits are here and not in the plan, because cleaning can make a question longer.
class _PlannerAnswer(BaseModel):
    possible_causes: list[PossibleCause] = Field(min_length=1, max_length=_MOST_POSSIBLE_CAUSES)
    questions: _Questions

    def to_plan(self) -> Plan:
        """Clean the questions, because the model wrote them after it read the alert."""
        questions = {
            Worker.LOGS: self.questions.logs,
            Worker.METRICS: self.questions.metrics,
            Worker.DEPLOYS: self.questions.deploys,
            Worker.PROVIDER_STATUS: self.questions.provider_status,
        }
        return Plan(
            possible_causes=self.possible_causes,
            questions={
                worker: clean_outside_text(question) for worker, question in questions.items()
            },
        )
