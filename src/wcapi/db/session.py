from sqlalchemy import event
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import ConnectionPoolEntry

from wcapi.config import get_settings

# How long a connection waits on a locked database before failing. The sync process is the
# only writer, but a pull can briefly lock the database.
BUSY_TIMEOUT_MS = 5000


def _set_sqlite_pragmas(dbapi_conn: DBAPIConnection, _record: ConnectionPoolEntry) -> None:
    # Set busy_timeout first so journal_mode=WAL waits instead of failing immediately if the
    # sync process briefly holds a lock. WAL lets API readers run while sync writes;
    # journal_mode persists in the file and busy_timeout is per connection.
    cur = dbapi_conn.cursor()
    try:
        cur.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        cur.execute("PRAGMA journal_mode=WAL")
    finally:
        cur.close()


# Turso locks the database file to one process unless this experimental feature is on. The
# sync process and each API worker are separate processes, so it is required. Turso ignores unknown
# feature names without an error; tests/test_db.py checks that a second process can connect.
TURSO_FEATURES = "multiprocess_wal"


def make_engine(url: str | None = None) -> AsyncEngine:
    url = url or get_settings().database_url
    connect_args = {"experimental_features": TURSO_FEATURES} if "+aioturso" in url else {}
    engine = create_async_engine(url, connect_args=connect_args)
    if engine.dialect.name == "sqlite":
        event.listen(engine.sync_engine, "connect", _set_sqlite_pragmas)
    return engine


def make_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)
