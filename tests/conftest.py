import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
import turso
from fastapi.testclient import TestClient

from wcapi.api.main import create_app
from wcapi.config import Settings

FIXTURES = Path(__file__).parent / "fixtures"


def split_sql(script: str) -> Iterator[str]:
    """Yield complete statements. pyturso's executescript mis-splits after non-ASCII text."""
    pending = ""
    for line in script.splitlines(keepends=True):
        pending += line
        if sqlite3.complete_statement(pending):
            yield pending
            pending = ""
    if pending.strip() and not all(
        ln.strip().startswith("--") for ln in pending.splitlines() if ln.strip()
    ):
        raise ValueError(f"incomplete SQL statement: {pending!r}")


def build_replica(path: Path) -> None:
    """Create a small stand-in for wcmktnewkeep.db: the upstream DDL plus seed rows."""
    conn = turso.connect(str(path))
    try:
        for name in ("replica_schema.sql", "replica_seed.sql"):
            for statement in split_sql((FIXTURES / name).read_text()):
                conn.execute(statement)
        conn.commit()
    finally:
        conn.close()


@pytest.fixture
def replica_url(tmp_path: Path) -> str:
    path = tmp_path / "replica.db"
    build_replica(path)
    return f"sqlite+aioturso:///{path}"


ALICE = {"Authorization": "Bearer token-alice"}  # MARKETS, DOCTRINES
BOB = {"Authorization": "Bearer token-bob"}  # no features


@pytest.fixture
def replica_client(replica_url: str) -> Iterator[TestClient]:
    with TestClient(create_app(Settings(database_url=replica_url))) as c:
        yield c
