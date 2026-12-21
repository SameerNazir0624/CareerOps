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
    pk = "SERIAL PRIMARY KEY" if database_url().startswith("postgresql") else "INTEGER PRIMARY KEY"
    with engine_for().begin() as conn:
        for ddl in (
            "CREATE INDEX IF NOT EXISTS idx_jobs_open_dismissed ON jobs(status, dismissed, posted_at)",
            "CREATE INDEX IF NOT EXISTS idx_ckf_owner_status ON candidate_knowledge_facts(owner_id, review_status)",
            "CREATE INDEX IF NOT EXISTS idx_cdoc_owner_cat ON candidate_documents(owner_id, category, is_current)",
            f"""CREATE TABLE IF NOT EXISTS local_pairing_codes (
                id {pk},
                owner_id VARCHAR(80) NOT NULL,
                device_name VARCHAR(160) NOT NULL,
                code_hash VARCHAR(64) NOT NULL UNIQUE,
                scopes VARCHAR(300) NOT NULL,
                expires_at VARCHAR(40) NOT NULL,
                used BOOLEAN NOT NULL DEFAULT FALSE,
                created_at VARCHAR(40) NOT NULL
            )""",
            f"""CREATE TABLE IF NOT EXISTS local_devices (
                id {pk},
                owner_id VARCHAR(80) NOT NULL,
                device_name VARCHAR(160) NOT NULL,
                token_hash VARCHAR(64) NOT NULL UNIQUE,
                scopes VARCHAR(300) NOT NULL,
                public_key_spki TEXT,
                key_fingerprint VARCHAR(64),
                revoked BOOLEAN NOT NULL DEFAULT FALSE,
                created_at VARCHAR(40) NOT NULL,
                last_seen_at VARCHAR(40)
            )""",
            f"""CREATE TABLE IF NOT EXISTS local_browser_tasks (
                id {pk},
                owner_id VARCHAR(80) NOT NULL,
                device_id INTEGER NOT NULL REFERENCES local_devices(id) ON DELETE CASCADE,
                workflow_id INTEGER NOT NULL REFERENCES application_workflows(id) ON DELETE CASCADE,
                action VARCHAR(32) NOT NULL,
                portal_url VARCHAR(1500) NOT NULL,
                payload_json TEXT NOT NULL,
                status VARCHAR(64) NOT NULL DEFAULT 'pending',
                lease_expires_at VARCHAR(40),
                result_json TEXT,
                created_at VARCHAR(40) NOT NULL,
                updated_at VARCHAR(40) NOT NULL
            )""",
            f"""CREATE TABLE IF NOT EXISTS discovery_schedule (
                id INTEGER PRIMARY KEY,
                interval_minutes INTEGER NOT NULL DEFAULT 360,
                last_run_at VARCHAR(40),
                last_success_at VARCHAR(40),
                next_run_at VARCHAR(40),
                last_status VARCHAR(64),
                last_summary_json TEXT
            )""",
            f"""CREATE TABLE IF NOT EXISTS autonomous_runs (
                id {pk},
                trigger VARCHAR(40) NOT NULL,
                status VARCHAR(40) NOT NULL,
                started_at VARCHAR(40) NOT NULL,
                finished_at VARCHAR(40),
                lease_expires_at VARCHAR(40),
                fetched_count INTEGER NOT NULL DEFAULT 0,
                eligible_count INTEGER NOT NULL DEFAULT 0,
                workflows_created INTEGER NOT NULL DEFAULT 0,
                tasks_queued INTEGER NOT NULL DEFAULT 0,
                failed_count INTEGER NOT NULL DEFAULT 0,
                error_summary TEXT,
                summary_json TEXT
            )""",
        ):
            conn.exec_driver_sql(ddl)
        from sqlalchemy import inspect

        existing_cols = {col["name"] for col in inspect(conn).get_columns("local_devices")}
        if "public_key_spki" not in existing_cols:
            conn.exec_driver_sql("ALTER TABLE local_devices ADD COLUMN public_key_spki TEXT")
        if "key_fingerprint" not in existing_cols:
            conn.exec_driver_sql("ALTER TABLE local_devices ADD COLUMN key_fingerprint VARCHAR(64)")


def dispose_engines() -> None:
    """Clear cached engines, chiefly for isolated test databases."""
    for engine in _ENGINES.values():
        engine.dispose()
    _ENGINES.clear()
