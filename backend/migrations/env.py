"""Run migrations explicitly; never initialize schema during API startup."""

import os

from alembic import context

from backend.core.database import make_engine
from backend.models import Base

config = context.config
target_metadata = Base.metadata


def database_url() -> str:
    value = os.environ.get("STUDIO_DATABASE_URL") or config.get_main_option("sqlalchemy.url")
    if not value:
        raise RuntimeError("Configure STUDIO_DATABASE_URL before running migrations")
    return value


def configure(connection=None, url=None) -> None:
    context.configure(
        connection=connection,
        url=url,
        target_metadata=target_metadata,
        literal_binds=connection is None,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        render_as_batch=connection is not None and connection.dialect.name == "sqlite",
    )
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    configure(url=database_url())
else:
    supplied_connection = config.attributes.get("connection")
    if supplied_connection is not None:
        configure(connection=supplied_connection)
    else:
        engine = make_engine(database_url())
        try:
            with engine.connect() as connection:
                configure(connection=connection)
        finally:
            engine.dispose()
