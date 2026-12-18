"""
SQLAlchemy engine/session for the relational application database (auth users
and telemetry).

This is the one place that knows how to reach that database, so pointing it at
Postgres in production is a single URL change (`TELEMETRY_DB_URL`). It is
deliberately separate from `metadata_store.py`, which stays on stdlib sqlite3:
that store serializes every write behind one global lock, and routing
high-frequency telemetry through it would make analytics contend with ingestion
and retrieval.

SQLite is the default so the app runs with no external service. Two SQLite
specifics are handled here because getting them wrong shows up as intermittent
"database is locked" errors under concurrency rather than as a clear failure:

  - WAL journaling, so the telemetry writer and dashboard readers do not block
    each other.
  - `check_same_thread=False`, because the telemetry worker thread writes while
    request threads read.
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.logger import get_logger

logger = get_logger(__name__)


class Base(DeclarativeBase):
    """Shared declarative base. Both `app.auth.models` and
    `app.telemetry.models` register against it so `create_all` sees every table
    from one import."""


_engine: Optional[Engine] = None
_SessionLocal: Optional[sessionmaker] = None


def _is_sqlite(url: str) -> bool:
    return url.startswith("sqlite")


def _is_memory_sqlite(url: str) -> bool:
    return _is_sqlite(url) and (":memory:" in url or "mode=memory" in url)


def build_engine(url: str, echo: bool = False) -> Engine:
    """Create an engine tuned for the target dialect."""
    kwargs: dict = {"echo": echo, "future": True}

    if _is_sqlite(url):
        # The telemetry worker thread writes on a different thread than the one
        # that created the session factory.
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
        if _is_memory_sqlite(url):
            # An in-memory database is per-connection unless every connection is
            # the SAME connection — without this, tests would see empty tables.
            kwargs["poolclass"] = StaticPool
    else:
        # Postgres and friends: keep a small pool and recycle connections so a
        # long-idle deployment doesn't hand out dead sockets.
        kwargs.update(pool_size=5, max_overflow=10, pool_pre_ping=True, pool_recycle=1800)

    engine = create_engine(url, **kwargs)

    if _is_sqlite(url) and not _is_memory_sqlite(url):
        @event.listens_for(engine, "connect")
        def _set_sqlite_pragmas(dbapi_connection, _record):  # pragma: no cover - driver hook
            cursor = dbapi_connection.cursor()
            try:
                # WAL lets readers and the writer proceed concurrently.
                cursor.execute("PRAGMA journal_mode=WAL")
                # NORMAL trades a small durability window for far fewer fsyncs.
                # Correct for telemetry: losing the last few analytics rows in a
                # hard crash is acceptable, stalling requests on fsync is not.
                cursor.execute("PRAGMA synchronous=NORMAL")
                cursor.execute("PRAGMA busy_timeout=30000")
            finally:
                cursor.close()

    return engine


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        from app.core.config import get_settings

        url = get_settings().telemetry_db_url
        _engine = build_engine(url)
        logger.info("Application database ready (%s).", _safe_url(url))
    return _engine


def get_session_factory() -> sessionmaker:
    global _SessionLocal
    if _SessionLocal is None:
        _SessionLocal = sessionmaker(
            bind=get_engine(), class_=Session, expire_on_commit=False, future=True
        )
    return _SessionLocal


def session_scope() -> Session:
    """A new Session. Callers are responsible for closing it — use as a
    context manager (`with session_scope() as s:`)."""
    return get_session_factory()()


def init_db() -> None:
    """Create any missing tables.

    `create_all` is enough for this schema: telemetry tables are append-only and
    additive, so there is no destructive migration to sequence. A real migration
    tool (Alembic) becomes worthwhile the first time a column has to change
    shape, and the models here are already Alembic-compatible.
    """
    # Imported for their side effect of registering on Base.metadata.
    from app.auth import models as _auth_models  # noqa: F401
    from app.telemetry import models as _telemetry_models  # noqa: F401
    from app.diagnostics import models as _diagnostics_models  # noqa: F401
    from app.guardrails import store as _guardrail_store  # noqa: F401
    from app.services.mcp import gate_config as _gate_config  # noqa: F401

    engine = get_engine()
    # Several workers start at once against a fresh database: `create_all` checks "does it exist?" and then
    # creates, so two workers can both decide "no" and the second CREATE fails with "already exists" (seen
    # live with --workers 3: one worker ran without analytics for its whole life). The loser just looks
    # again -- the table is there now.
    import random
    import time as _time

    from sqlalchemy.exc import OperationalError, ProgrammingError

    for attempt in range(8):
        try:
            Base.metadata.create_all(bind=engine)
            _add_missing_columns(engine)
            return
        except (OperationalError, ProgrammingError) as exc:
            text = str(exc).lower()
            racing = "already exists" in text or "duplicate column" in text or "locked" in text
            if not racing or attempt == 7:
                raise
            _time.sleep(0.1 + random.random() * 0.3)


def _add_missing_columns(engine: Engine) -> None:
    """Add columns present in the models but missing from an existing table.

    `create_all` is a no-op on a table that already exists, so a column added to
    a model after a deployment has been running (`users.tenant_id`,
    `users.role`) would otherwise never appear and every query naming it would
    fail at runtime. Mirrors the additive-ALTER convention `metadata_store.py`
    already uses for its stdlib-sqlite3 schema.

    Deliberately conservative: only columns that are nullable or carry a
    server_default are added, because those are the only ones an existing row
    can satisfy without inventing data. Anything else needs a real migration
    and is reported rather than guessed at.
    """
    from sqlalchemy import inspect, text
    from sqlalchemy.schema import CreateColumn

    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    with engine.begin() as connection:
        for table in Base.metadata.sorted_tables:
            if table.name not in existing_tables:
                continue
            present = {c["name"] for c in inspector.get_columns(table.name)}
            for column in table.columns:
                if column.name in present:
                    continue
                if not (column.nullable or column.server_default is not None):
                    logger.error(
                        "Column %s.%s is missing and cannot be added automatically "
                        "(NOT NULL with no server default); a migration is required.",
                        table.name, column.name,
                    )
                    continue
                ddl = CreateColumn(column).compile(engine)
                connection.execute(text(f"ALTER TABLE {table.name} ADD COLUMN {ddl}"))
                logger.info("Added missing column %s.%s", table.name, column.name)


def reset_for_tests(url: str) -> None:
    """Point the module at a fresh database. Test-only."""
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = build_engine(url)
    _SessionLocal = None
    init_db()


def _safe_url(url: str) -> str:
    """Redact credentials before logging a database URL."""
    if "@" not in url:
        return url
    scheme, _, rest = url.partition("://")
    _, _, host = rest.rpartition("@")
    return f"{scheme}://***@{host}"
