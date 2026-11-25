"""Ingest jobs: fetch from ESI, map into our own tables. Nothing here is served as-is."""

import asyncio
import logging
from datetime import date

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from wcapi.config import Settings
from wcapi.db.models import EsiResource, MarketHistory, Region
from wcapi.worker.esi import EsiClient, EsiResponse, utcnow

log = logging.getLogger(__name__)

_CHUNK = 500

# Turso/SQLite allows one writer at a time. The worker's concurrent jobs take turns writing
# rather than relying on busy_timeout. (The API process only reads; WAL readers don't block.)
_write_lock = asyncio.Lock()


async def _fresh(session: AsyncSession, key: str) -> EsiResource | None:
    """Return the stored resource row; caller skips fetching while `expires` is in the future."""
    return await session.get(EsiResource, key)


def _is_fresh(res: EsiResource | None) -> bool:
    return res is not None and res.expires is not None and res.expires > utcnow()


async def _store_meta(
    session: AsyncSession, key: str, resp: EsiResponse, prior: EsiResource | None
) -> None:
    stmt = insert(EsiResource).values(
        key=key,
        etag=resp.etag or (prior.etag if prior else None),
        last_modified=resp.last_modified or (prior.last_modified if prior else None),
        expires=resp.expires,
        fetched_at=utcnow(),
    )
    await session.execute(
        stmt.on_conflict_do_update(
            index_elements=["key"],
            set_={c: stmt.excluded[c] for c in ("etag", "last_modified", "expires", "fetched_at")},
        )
    )


async def refresh_regions(
    esi: EsiClient, maker: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    key = "/universe/regions"
    async with _write_lock, maker() as session:
        prior = await _fresh(session, key)
        if not _is_fresh(prior):
            resp = await esi.get(
                key,
                etag=prior.etag if prior else None,
                last_modified=prior.last_modified if prior else None,
            )
            if resp.status == 200:
                now = utcnow()
                ids: list[int] = resp.data
                stmt = insert(Region).values([{"region_id": i, "fetched_at": now} for i in ids])
                await session.execute(stmt.on_conflict_do_nothing(index_elements=["region_id"]))
            await _store_meta(session, key, resp, prior)
            await session.commit()

        region_ids = (await session.scalars(select(Region.region_id))).all()

    for region_id in region_ids:
        await _refresh_region_name(esi, maker, region_id)
    log.info("regions refreshed (%d known)", len(region_ids))


async def _refresh_region_name(
    esi: EsiClient, maker: async_sessionmaker[AsyncSession], region_id: int
) -> None:
    key = f"/universe/regions/{region_id}"
    async with _write_lock, maker() as session:
        prior = await _fresh(session, key)
        if _is_fresh(prior):
            return
        resp = await esi.get(
            key,
            etag=prior.etag if prior else None,
            last_modified=prior.last_modified if prior else None,
        )
        if resp.status == 200:
            region = await session.get(Region, region_id)
            if region is not None:
                region.name = resp.data["name"]
                region.fetched_at = utcnow()
        await _store_meta(session, key, resp, prior)
        await session.commit()


async def refresh_history(
    esi: EsiClient,
    maker: async_sessionmaker[AsyncSession],
    region_id: int,
    type_id: int,
) -> None:
    path = f"/markets/{region_id}/history"
    key = f"{path}?type_id={type_id}"
    async with _write_lock, maker() as session:
        prior = await _fresh(session, key)
        if _is_fresh(prior):
            return
        resp = await esi.get(
            path,
            params={"type_id": type_id},
            etag=prior.etag if prior else None,
            last_modified=prior.last_modified if prior else None,
        )
        if resp.status == 200:
            now = utcnow()
            rows = [
                {
                    "region_id": region_id,
                    "type_id": type_id,
                    "date": date.fromisoformat(r["date"]),
                    "average": r["average"],
                    "highest": r["highest"],
                    "lowest": r["lowest"],
                    "order_count": r["order_count"],
                    "volume": r["volume"],
                    "fetched_at": now,
                }
                for r in resp.data
            ]
            for i in range(0, len(rows), _CHUNK):
                stmt = insert(MarketHistory).values(rows[i : i + _CHUNK])
                await session.execute(
                    stmt.on_conflict_do_update(
                        index_elements=["region_id", "type_id", "date"],
                        set_={
                            c: stmt.excluded[c]
                            for c in (
                                "average",
                                "highest",
                                "lowest",
                                "order_count",
                                "volume",
                                "fetched_at",
                            )
                        },
                    )
                )
        await _store_meta(session, key, resp, prior)
        await session.commit()
    log.info("history %s -> %s", key, resp.status)


async def refresh_all_history(
    esi: EsiClient, maker: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    for region_id in settings.market_region_ids:
        for type_id in settings.market_type_ids:
            await refresh_history(esi, maker, region_id, type_id)
