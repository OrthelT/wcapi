import datetime as dt

from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import AsyncConnection

from wcapi.db import replica
from wcapi.db.models import Base
from wcapi.db.session import make_engine, make_sessionmaker


def test_replica_metadata_is_separate_from_app_metadata():
    # init_db runs Base.metadata.create_all; it must never include replica tables.
    assert replica.ReplicaBase.metadata is not Base.metadata


async def test_every_mapped_column_exists_in_fixture_schema(replica_url: str):
    def table_columns(sync_conn) -> dict[str, set[str]]:
        insp = inspect(sync_conn)
        return {t: {c["name"] for c in insp.get_columns(t)} for t in insp.get_table_names()}

    engine = make_engine(replica_url)
    try:
        async with engine.connect() as conn:
            assert isinstance(conn, AsyncConnection)
            actual = await conn.run_sync(table_columns)
    finally:
        await engine.dispose()
    for name, table in replica.ReplicaBase.metadata.tables.items():
        assert name in actual, name
        assert {c.name for c in table.columns} <= actual[name], name


async def test_models_read_replica_storage_formats(replica_url: str):
    engine = make_engine(replica_url)
    try:
        async with make_sessionmaker(engine)() as s:
            stat = await s.get(replica.MarketStat, 34)
            assert stat is not None
            assert stat.last_update == dt.datetime(2026, 11, 25, 7, 26, 40, 898904)
            assert stat.category_name == "Material"

            buys = (
                await s.scalars(
                    select(replica.MarketOrder).where(
                        replica.MarketOrder.type_id == 34, replica.MarketOrder.is_buy_order
                    )
                )
            ).all()
            assert {o.order_id for o in buys} == {1003, 1004}

            history = (
                await s.scalars(
                    select(replica.MarketHistory)
                    .where(replica.MarketHistory.type_id == "34")
                    .order_by(replica.MarketHistory.date)
                )
            ).all()
            assert [h.date for h in history] == [dt.datetime(2026, 11, d) for d in (22, 23, 24)]

            items = (
                await s.scalars(
                    select(replica.DoctrineItem).where(replica.DoctrineItem.fit_id == 39)
                )
            ).all()
            assert sorted(i.fits_on_mkt for i in items) == [7.5, 15.0]

            fits = (
                await s.scalars(select(replica.DoctrineFit).where(replica.DoctrineFit.fit_id == 39))
            ).all()
            assert {f.doctrine_name for f in fits} == {"Hurricane Fleet", "冬季飓风"}

            target = await s.get(replica.ShipTarget, 39)
            assert target is not None and target.ship_target == 20
            assert await s.get(replica.ShipTarget, 40) is None

            jita = await s.get(replica.JitaPrice, 34)
            assert jita is not None and jita.last_updated == dt.datetime(
                2026, 11, 25, 6, 35, 24, 744715
            )

            log = await s.get(replica.UpdateLog, "market_history")
            assert log is not None and log.timestamp.date() == dt.date(2026, 11, 24)

            assert (await s.get(replica.WatchlistItem, 24702)) is not None
            leads = (await s.scalars(select(replica.LeadShip))).all()
            assert {lead.lead_ship for lead in leads} == {24702}
    finally:
        await engine.dispose()
