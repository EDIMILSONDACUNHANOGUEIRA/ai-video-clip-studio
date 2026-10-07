"""Engine setup only; schema changes must run through Alembic explicitly."""

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from backend.models import Base


def make_engine(database_url: str) -> Engine:
    options: dict = {"pool_pre_ping": True, "hide_parameters": True, "echo": False}
    if database_url.startswith("sqlite"):
        options["connect_args"] = {"check_same_thread": False, "timeout": 30}
        if database_url.endswith(":memory:") or database_url in {"sqlite://", "sqlite+pysqlite://"}:
            options["poolclass"] = StaticPool
    engine = create_engine(database_url, **options)
    if engine.dialect.name == "sqlite":

        @event.listens_for(engine, "connect")
        def sqlite_constraints(connection, record) -> None:
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    return engine


def make_session_factory(engine: Engine, *, settings=None) -> sessionmaker[Session]:
    sessions = sessionmaker(bind=engine, expire_on_commit=False, autoflush=True)
    if settings is not None and settings.realtime_enabled and not settings.test_mode:
        from backend.services.realtime import enable_notifications

        enable_notifications(sessions, settings)
    return sessions


__all__ = ["Base", "make_engine", "make_session_factory"]
