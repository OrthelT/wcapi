import asyncio
import sys
from pathlib import Path

from sqlalchemy import text

from wcapi.db.session import BUSY_TIMEOUT_MS, _set_sqlite_pragmas, make_engine


async def test_engine_sets_wal_and_busy_timeout(tmp_path: Path):
    engine = make_engine(f"sqlite+aioturso:///{tmp_path / 'p.db'}")
    try:
        async with engine.connect() as conn:
            assert (await conn.execute(text("PRAGMA journal_mode"))).scalar() == "wal"
            assert (await conn.execute(text("PRAGMA busy_timeout"))).scalar() == BUSY_TIMEOUT_MS
    finally:
        await engine.dispose()


def test_sqlite_pragmas_set_busy_timeout_before_wal():
    executed: list[str] = []

    class FakeCursor:
        def execute(self, sql: str) -> None:
            executed.append(sql)

        def close(self) -> None:
            pass

    class FakeConn:
        def cursor(self) -> FakeCursor:
            return FakeCursor()

    _set_sqlite_pragmas(FakeConn(), None)  # type: ignore[arg-type]
    assert executed == [f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}", "PRAGMA journal_mode=WAL"]


# Runs in a separate process, like an API worker reading while the sync process is connected.
_READER = """
import asyncio, sys
from sqlalchemy import text
from wcapi.db.session import make_engine

async def main():
    engine = make_engine(sys.argv[1])
    async with engine.connect() as conn:
        print((await conn.execute(text("SELECT count(*) FROM t"))).scalar())
    await engine.dispose()

asyncio.run(main())
"""


async def test_second_process_can_read_while_first_is_connected(tmp_path: Path):
    url = f"sqlite+aioturso:///{tmp_path / 'mp.db'}"
    engine = make_engine(url)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("CREATE TABLE t (x INTEGER)"))
            await conn.execute(text("INSERT INTO t VALUES (1), (2)"))
            await conn.commit()

            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-c",
                _READER,
                url,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            out, err = await asyncio.wait_for(proc.communicate(), timeout=30)
            assert proc.returncode == 0, err.decode()
            assert out.decode().strip() == "2"
    finally:
        await engine.dispose()
