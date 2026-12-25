"""Run by Alembic for every command. The caller provides the open connection."""

from alembic import context

from incident_investigator.evidence import Base

# Unused, but only an imported table is part of Base.metadata.
from incident_investigator.investigation import report_storage  # noqa: F401
from incident_investigator.webhook import alert_storage  # noqa: F401

# LangGraph creates and updates these itself. By their exact names, so that any other unknown
# table is still noticed.
_CHECKPOINT_TABLES = frozenset(
    {"checkpoints", "checkpoint_blobs", "checkpoint_writes", "checkpoint_migrations"}
)


def _is_ours(name: str | None, object_type: str, _parent_names: object) -> bool:
    is_checkpoint_table = object_type == "table" and name in _CHECKPOINT_TABLES
    return not is_checkpoint_table


context.configure(
    connection=context.config.attributes["connection"],
    target_metadata=Base.metadata,
    include_name=_is_ours,
)
with context.begin_transaction():
    context.run_migrations()
