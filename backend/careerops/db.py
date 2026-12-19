"""Environment-driven SQLAlchemy engine and Alembic migration helpers."""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, Engine, create_engine
from sqlalchemy.pool import StaticPool

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SQLITE_PATH = ROOT / "backend" / "careerops.sqlite3"
_ENGINES: dict[str, Engine] = {}


def database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if url:
        if url.startswith("postgres://"):
            url = "postgresql+psycopg://" + url[len("postgres://"):]
        elif url.startswith("postgresql://") and "+" not in url.split(":", 1)[0]:
            url = "postgresql+psycopg://" + url[len("postgresql://"):]
        return url
    legacy_path = os.environ.get("CAREEROPS_DB")
    path = Path(legacy_path).expanduser().resolve() if legacy_path else DEFAULT_SQLITE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{path.as_posix()}"


def engine_for(url: str | None = None) -> Engine:
    target = url or database_url()
    if target in _ENGINES:
        return _ENGINES[target]
    if target.startswith("sqlite"):
        connect_args = {"check_same_thread": False, "timeout": 10}
        if target.endswith(":memory:") or target.endswith("/:memory:"):
            engine = create_engine(target, connect_args=connect_args, poolclass=StaticPool)
            _ENGINES[target] = engine
            return engine
        engine = create_engine(target, connect_args=connect_args, pool_pre_ping=True)
        from sqlalchemy import event

        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_connection, _record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.close()

    else:
        engine = create_engine(target, pool_pre_ping=True, pool_recycle=300, pool_size=3, max_overflow=2, pool_timeout=20)
    _ENGINES[target] = engine
    return engine


@contextmanager
def session() -> Iterator[Connection]:
    """Open a short transaction; commit on success and roll back on error."""
    with engine_for().begin() as connection:
        yield connection


def migrate() -> None:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url().replace("%", "%%"))
    command.upgrade(config, "head")


def dispose_engines() -> None:
    """Clear cached engines, chiefly for isolated test databases."""
    for engine in _ENGINES.values():
        engine.dispose()
    _ENGINES.clear()
