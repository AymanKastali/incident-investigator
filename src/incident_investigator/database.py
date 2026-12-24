"""The investigator's own database: where it is, and how its tables are created."""

from alembic import command
from alembic.config import Config
from sqlalchemy import NullPool, create_engine

# Names no host or user, so psycopg reads the standard PG* environment variables.
DATABASE_URL_FROM_ENVIRONMENT = "postgresql+psycopg://"


def migrate(database_url: str) -> None:
    """Bring the tables to the latest version. Changes nothing if they already are."""
    engine = create_engine(database_url, poolclass=NullPool)
    with engine.begin() as connection:
        config = Config(attributes={"connection": connection})
        config.set_main_option("script_location", "incident_investigator:migrations")
        command.upgrade(config, "head")
