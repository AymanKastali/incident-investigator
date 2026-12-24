"""The investigator's own database: where it is, and how its tables are created."""

from alembic import command
from alembic.config import Config
from langgraph.checkpoint.postgres import PostgresSaver
from sqlalchemy import NullPool, create_engine, make_url

# Names no host or user, so psycopg reads the standard PG* environment variables.
DATABASE_URL_FROM_ENVIRONMENT = "postgresql+psycopg://"
# The same for psycopg itself, which takes a connection string without a driver name.
CONNECTION_STRING_FROM_ENVIRONMENT = ""


def migrate(database_url: str) -> None:
    """Bring the tables to the latest version. Changes nothing if they already are."""
    _migrate_our_tables(database_url)
    _migrate_checkpoint_tables(database_url)


def _migrate_our_tables(database_url: str) -> None:
    engine = create_engine(database_url, poolclass=NullPool)
    with engine.begin() as connection:
        config = Config(attributes={"connection": connection})
        config.set_main_option("script_location", "incident_investigator:migrations")
        command.upgrade(config, "head")


def _migrate_checkpoint_tables(database_url: str) -> None:
    """Let LangGraph create its tables, over a connection of its own as it requires."""
    libpq_url = make_url(database_url).set(drivername="postgresql")
    connection_string = libpq_url.render_as_string(hide_password=False)
    with PostgresSaver.from_conn_string(connection_string) as checkpointer:
        checkpointer.setup()
