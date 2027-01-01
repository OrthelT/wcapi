import hashlib
import os
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import turso
from fastapi.testclient import TestClient

from wcapi.api.main import create_app
from wcapi.config import ApiUser, Settings

if TYPE_CHECKING:
    from sso_util import Live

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


def build_sde_replica(path: Path, rows: list[tuple[int, str, int | None]]) -> None:
    """Create a stand-in for sdelite2.db with (typeID, typeName, is_buildable) rows."""
    conn = turso.connect(str(path))
    try:
        for statement in split_sql((FIXTURES / "sde_schema.sql").read_text()):
            conn.execute(statement)
        for row in rows:
            conn.execute(
                "INSERT INTO sdetypes (typeID, typeName, is_buildable) VALUES (?, ?, ?)", row
            )
        conn.commit()
    finally:
        conn.close()
    path.with_name(f"{path.name}-info").touch()  # Turso writes it after the first download


@pytest.fixture(autouse=True)
def isolate_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ignore a developer's .env, WCAPI_* and TURSO_* variables: tests see only the settings
    they pass."""
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    for name in list(os.environ):
        if name.startswith(("WCAPI_", "TURSO_")):
            monkeypatch.delenv(name)


@pytest.fixture
def replica_url(tmp_path: Path) -> str:
    path = tmp_path / "replica.db"
    build_replica(path)
    return f"sqlite+aioturso:///{path}"


ALICE_TOKEN = "test-token-alice"
BOB_TOKEN = "test-token-bob"
ALICE = {"Authorization": f"Bearer {ALICE_TOKEN}"}  # MARKETS, DOCTRINES
BOB = {"Authorization": f"Bearer {BOB_TOKEN}"}  # no features


def sha256_hex(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# Settings.api_tokens is keyed by the token's SHA-256 digest, never the token.
API_TOKENS = {
    sha256_hex(ALICE_TOKEN): ApiUser(
        username="alice", features=frozenset({"MARKETS", "DOCTRINES"})
    ),
    sha256_hex(BOB_TOKEN): ApiUser(username="bob"),
}


@pytest.fixture
def replica_client(replica_url: str) -> Iterator[TestClient]:
    with TestClient(create_app(Settings(database_url=replica_url, api_tokens=API_TOKENS))) as c:
        yield c


@pytest.fixture
def live(replica_url: str) -> Iterator["Live"]:
    """The API with EVE SSO sign-in on, listening on a local port (see sso_util.live_server)."""
    from sso_util import live_server

    with live_server(replica_url) as server:
        yield server
