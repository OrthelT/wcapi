from pathlib import Path

from sqlalchemy import text

from wcapi.db.session import BUSY_TIMEOUT_MS, make_engine


async def test_engine_sets_wal_and_busy_timeout(tmp_path: Path):
    engine = make_engine(f"sqlite+aioturso:///{tmp_path / 'p.db'}")
    try:
        async with engine.connect() as conn:
            assert (await conn.execute(text("PRAGMA journal_mode"))).scalar() == "wal"
            assert (await conn.execute(text("PRAGMA busy_timeout"))).scalar() == BUSY_TIMEOUT_MS
    finally:
        await engine.dispose()
