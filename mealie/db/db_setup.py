from collections.abc import Generator
from contextlib import contextmanager

import sqlalchemy as sa
from sqlalchemy.engine import Engine
from sqlalchemy.event import listens_for
from sqlalchemy.orm import sessionmaker
from sqlalchemy.orm.session import Session
from sqlalchemy.pool import QueuePool

from mealie.core.config import get_app_settings

settings = get_app_settings()


def _pool_engine_kwargs(db_url: str) -> dict[str, object]:
    """Pool sizing for network databases (PostgreSQL).

    The defaults match SQLAlchemy's historical QueuePool defaults so existing
    deployments are unaffected. The values are configurable via
    ``DB_POOL_SIZE`` / ``DB_MAX_OVERFLOW`` / ``DB_POOL_TIMEOUT`` /
    ``DB_POOL_RECYCLE`` so deployments behind a small PostgreSQL
    ``max_connections`` (or a benchmark with a tiny pool) can bound how many
    connections the application may hold.
    """
    if "sqlite" in db_url:
        # SQLite engines use SQLAlchemy's SQLite-specific pool strategy;
        # QueuePool sizing does not apply.
        return {}

    return {
        "poolclass": QueuePool,
        "pool_size": settings.DB_POOL_SIZE,
        "max_overflow": settings.DB_MAX_OVERFLOW,
        "pool_timeout": settings.DB_POOL_TIMEOUT,
        "pool_recycle": settings.DB_POOL_RECYCLE,
    }


@listens_for(Engine, "connect")
def set_sqlite_pragma_journal_wal(dbapi_connection, connection_record):
    """
    Automatically enables SQLite's WAL journal mode if the setting is activated.

    This is a persistent setting, so turning it off down the line doesn't revert back to the original journal mode.

    Write-Ahead-Log enables sqlite to be used concurrently by multiple readers and writers (writes still happen
    sequentially).
    """
    global settings
    if settings.DB_ENGINE != "sqlite" or not settings.SQLITE_MIGRATE_JOURNAL_WAL:
        return
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.close()


@listens_for(Engine, "connect")
def set_sqlite_pragma_testing(dbapi_connection, connection_record):
    """Trades durability for speed against the disposable test database."""

    global settings
    if not settings.TESTING or settings.DB_ENGINE != "sqlite":
        return

    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA synchronous=OFF")
    if not settings.SQLITE_MIGRATE_JOURNAL_WAL:
        cursor.execute("PRAGMA journal_mode=MEMORY")
    cursor.close()


def sql_global_init(db_url: str):
    connect_args = {}
    if "sqlite" in db_url:
        connect_args["check_same_thread"] = False

    engine = sa.create_engine(
        db_url,
        echo=False,
        connect_args=connect_args,
        pool_pre_ping=True,
        future=True,
        **_pool_engine_kwargs(db_url),
    )

    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)

    return SessionLocal, engine


SessionLocal, engine = sql_global_init(settings.DB_URL)  # type: ignore


@contextmanager
def session_context() -> Generator[Session]:
    """
    session_context() provides a managed session to the database that is automatically
    closed when the context is exited. This is the preferred method of accessing the
    database.

    Note: use `generate_session` when using the `Depends` function from FastAPI.

    The session is closed (and its connection returned to the pool) on exit. It does
    NOT commit: callers that perform writes must commit/roll back at their own
    business-operation boundary (the repositories already do this for their CRUD
    methods). Prefer `session_unit` when a single unit-of-work should commit
    automatically.
    """
    global SessionLocal
    sess = SessionLocal()
    try:
        yield sess
    finally:
        sess.close()


@contextmanager
def session_unit() -> Generator[Session]:
    """
    Bound one business operation to a single session/transaction lifecycle.

    The Session (and therefore a pool connection) is acquired lazily on the first
    SQL statement and is released back to the pool as soon as the block exits:
    the block commits on success and rolls back on exception, then closes the
    session. This keeps the original commit/rollback boundary of the wrapped
    operation -- all reads and writes inside the block stay one atomic unit --
    while ensuring a connection is never held across unrelated blocking work.

    Blocking external steps (HTTP/webhook delivery, AI calls, scraping, media
    processing, sleeps/polls) must happen AFTER exiting this context, using the
    plain data/materialized schemas returned from the persistence work.
    """
    global SessionLocal
    sess = SessionLocal()
    try:
        yield sess
        sess.commit()
    except Exception:
        sess.rollback()
        raise
    finally:
        sess.close()


def generate_session() -> Generator[Session]:
    """
    WARNING: This function should _only_ be called when used with
    using the `Depends` function from FastAPI. This function will leak
    sessions if used outside of the context of a request.

    Use `with_session` instead. That function will allow you to use the
    session within a context manager
    """
    global SessionLocal
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
