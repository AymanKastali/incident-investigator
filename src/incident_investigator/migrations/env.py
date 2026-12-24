"""Run by Alembic for every command. The caller provides the open connection."""

from alembic import context

from incident_investigator.evidence import Base

context.configure(connection=context.config.attributes["connection"], target_metadata=Base.metadata)
with context.begin_transaction():
    context.run_migrations()
