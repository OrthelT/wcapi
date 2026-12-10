"""Market MCP tools (require the `MARKETS` feature)."""

import datetime as dt
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, Field
from sqlalchemy import asc, desc, func, select

from wcapi.api import schemas
from wcapi.api.caching import utc, utc_or_none
from wcapi.api.freshness import updated_at
from wcapi.db import replica
from wcapi.mcp.auth import open_session, require_feature

SortField = Literal[
    "type_name",
    "price",
    "min_price",
    "avg_volume",
    "total_volume_remain",
    "days_remaining",
]

MoverMetric = Literal["price_change_pct", "volume_change_pct"]
MoverDirection = Literal["up", "down", "both"]


class PriceItemRequest(BaseModel):
    type_id: int | None = Field(default=None, description="EVE type ID.")
    type_name: str | None = Field(default=None, description="Exact EVE item name.")
    quantity: int = Field(default=1, ge=1, description="Quantity to price.")


_SORT_COLUMNS = {
    "type_name": replica.MarketStat.type_name,
    "price": replica.MarketStat.price,
    "min_price": replica.MarketStat.min_price,
    "avg_volume": replica.MarketStat.avg_volume,
    "total_volume_remain": replica.MarketStat.total_volume_remain,
    "days_remaining": replica.MarketStat.days_remaining,
}


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(value, high))


def _stat_dict(row: replica.MarketStat) -> dict[str, Any]:
    return schemas.MarketStat.model_validate(row, from_attributes=True).model_dump(mode="json")


def _order_dict(row: replica.MarketOrder) -> dict[str, Any]:
    return schemas.Order(
        order_id=row.order_id,
        price=row.price,
        volume_remain=row.volume_remain,
        issued=utc(row.issued),
        duration=row.duration,
    ).model_dump(mode="json")


def register(mcp: FastMCP) -> None:
    @mcp.tool()
    async def search_market_items(
        query: str | None = None,
        category_id: int | None = None,
        category_name: str | None = None,
        group_id: int | None = None,
        group_name: str | None = None,
        sort_by: SortField = "type_name",
        descending: bool = False,
        limit: int = 25,
    ) -> dict[str, Any]:
        """Search Winter Coalition market stats by item name, category, or group.

        Returns bounded results (`limit` clamped to 1..100) along with `total_matches`.
        """
        require_feature("MARKETS")
        clamped = _clamp(limit, 1, 100)
        ms = replica.MarketStat

        filters = []
        if query:
            filters.append(func.lower(ms.type_name).contains(query.strip().lower()))
        if category_id is not None:
            filters.append(ms.category_id == category_id)
        if category_name:
            filters.append(func.lower(ms.category_name).contains(category_name.strip().lower()))
        if group_id is not None:
            filters.append(ms.group_id == group_id)
        if group_name:
            filters.append(func.lower(ms.group_name).contains(group_name.strip().lower()))

        sort_col = _SORT_COLUMNS[sort_by]
        order_expr = desc(sort_col) if descending else asc(sort_col)

        async with open_session() as session:
            total = await session.scalar(select(func.count()).select_from(ms).where(*filters)) or 0
            rows = list(
                await session.scalars(
                    select(ms).where(*filters).order_by(order_expr, ms.type_id).limit(clamped)
                )
            )
            ts = await updated_at(session, "marketstats")
            return {
                "updated_at": ts.isoformat() if ts else None,
                "total_matches": total,
                "returned": len(rows),
                "items": [_stat_dict(r) for r in rows],
            }

    @mcp.tool()
    async def get_market_item(
        type_id: int | None = None,
        type_name: str | None = None,
    ) -> dict[str, Any]:
        """Get detailed Winter Coalition market stats and Jita comparison for one item.

        Pass either `type_id` or exact `type_name` (case-insensitive).
        """
        require_feature("MARKETS")
        if type_id is None and not type_name:
            raise ValueError("Provide either type_id or type_name")

        async with open_session() as session:
            row: replica.MarketStat | None
            if type_id is not None:
                row = await session.get(replica.MarketStat, type_id)
            else:
                assert type_name is not None
                row = await session.scalar(
                    select(replica.MarketStat).where(
                        func.lower(replica.MarketStat.type_name) == type_name.strip().lower()
                    )
                )
            if row is None:
                raise ValueError("Item not found in tracked market stats")

            jita = await session.get(replica.JitaPrice, row.type_id)
            detail = schemas.MarketStatDetail(
                **schemas.MarketStat.model_validate(row, from_attributes=True).model_dump(),
                updated_at=await updated_at(session, "marketstats"),
                jita=schemas.JitaPrice(
                    sell_price=jita.sell_price,
                    buy_price=jita.buy_price,
                    updated_at=utc_or_none(jita.last_updated),
                )
                if jita
                else None,
            )
            result = detail.model_dump(mode="json")
            if jita and jita.sell_price and jita.sell_price > 0:
                result["jita_sell_markup_pct"] = round(
                    (row.price - jita.sell_price) / jita.sell_price * 100, 2
                )
            else:
                result["jita_sell_markup_pct"] = None
            return result

    @mcp.tool()
    async def get_order_book(
        type_id: int,
        side: Literal["sell", "buy"] | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        """Get top open sell and/or buy orders for an item, sorted best-price first.

        `limit` (1..100, default 20) bounds the number of orders returned per side.
        """
        require_feature("MARKETS")
        clamped = _clamp(limit, 1, 100)
        orders = replica.MarketOrder

        async with open_session() as session:
            q = select(orders).where(orders.type_id == type_id)
            if side is not None:
                q = q.where(orders.is_buy_order == (side == "buy"))
            rows = list(await session.scalars(q))
            sells = sorted(
                (r for r in rows if not r.is_buy_order), key=lambda r: (r.price, r.order_id)
            )
            buys = sorted((r for r in rows if r.is_buy_order), key=lambda r: (-r.price, r.order_id))
            ts = await updated_at(session, "marketorders")
            return {
                "type_id": type_id,
                "updated_at": ts.isoformat() if ts else None,
                "total_sell_orders": len(sells) if side in (None, "sell") else None,
                "total_buy_orders": len(buys) if side in (None, "buy") else None,
                "sell": [_order_dict(r) for r in sells[:clamped]]
                if side in (None, "sell")
                else None,
                "buy": [_order_dict(r) for r in buys[:clamped]] if side in (None, "buy") else None,
            }

    @mcp.tool()
    async def get_market_history(type_id: int, days: int = 30) -> dict[str, Any]:
        """Get daily price and volume history for an item plus summary statistics.

        `days` is clamped to 1..730 and ends at the latest day loaded upstream.
        """
        require_feature("MARKETS")
        clamped_days = _clamp(days, 1, 730)
        history = replica.MarketHistory

        async with open_session() as session:
            latest = await session.scalar(select(func.max(history.date)))
            rows: list[replica.MarketHistory] = []
            if latest is not None:
                start = latest - dt.timedelta(days=clamped_days - 1)
                rows = list(
                    await session.scalars(
                        select(history)
                        .where(history.type_id == str(type_id), history.date >= start)
                        .order_by(history.date)
                    )
                )
            ts = await updated_at(session, "market_history")
            body = schemas.MarketHistory(
                type_id=type_id,
                updated_at=ts,
                history=[
                    schemas.HistoryDay(
                        date=r.date.date(),
                        average=r.average,
                        volume=r.volume,
                        highest=r.highest,
                        lowest=r.lowest,
                        order_count=r.order_count,
                    )
                    for r in rows
                ],
            )
            result = body.model_dump(mode="json")
            if rows:
                total_vol = sum(r.volume for r in rows)
                result["summary"] = {
                    "days_returned": len(rows),
                    "total_volume": total_vol,
                    "avg_daily_volume": round(total_vol / len(rows), 2),
                    "avg_price": round(sum(r.average for r in rows) / len(rows), 2),
                    "min_price": min(r.lowest for r in rows),
                    "max_price": max(r.highest for r in rows),
                }
            else:
                result["summary"] = None
            return result

    @mcp.tool()
    async def get_watchlist(
        query: str | None = None,
        category_id: int | None = None,
        group_id: int | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        """List items on the Winter Coalition market watchlist."""
        require_feature("MARKETS")
        clamped = _clamp(limit, 1, 200)
        wl = replica.WatchlistItem

        filters = []
        if query:
            filters.append(func.lower(wl.type_name).contains(query.strip().lower()))
        if category_id is not None:
            filters.append(wl.category_id == category_id)
        if group_id is not None:
            filters.append(wl.group_id == group_id)

        async with open_session() as session:
            total = await session.scalar(select(func.count()).select_from(wl).where(*filters)) or 0
            rows = list(
                await session.scalars(
                    select(wl).where(*filters).order_by(wl.type_id).limit(clamped)
                )
            )
            return {
                "total_matches": total,
                "returned": len(rows),
                "items": [
                    schemas.TypeInfo.model_validate(r, from_attributes=True).model_dump(mode="json")
                    for r in rows
                ],
            }

    @mcp.tool()
    async def get_low_stock_items(
        max_days: float = 5.0,
        min_daily_volume: float = 1.0,
        category_name: str | None = None,
        group_name: str | None = None,
        only_watchlist: bool = False,
        limit: int = 25,
    ) -> dict[str, Any]:
        """Find actively traded items running low on local market supply.

        Filters tracked market items with `days_remaining <= max_days` and
        `avg_volume >= min_daily_volume`, ranked by fewest days remaining first.
        """
        require_feature("MARKETS")
        clamped = _clamp(limit, 1, 100)
        ms = replica.MarketStat

        filters = [
            ms.days_remaining <= max_days,
            ms.avg_volume >= min_daily_volume,
        ]
        if category_name:
            filters.append(func.lower(ms.category_name).contains(category_name.strip().lower()))
        if group_name:
            filters.append(func.lower(ms.group_name).contains(group_name.strip().lower()))
        if only_watchlist:
            filters.append(ms.type_id.in_(select(replica.WatchlistItem.type_id)))

        async with open_session() as session:
            total = await session.scalar(select(func.count()).select_from(ms).where(*filters)) or 0
            rows = list(
                await session.scalars(
                    select(ms)
                    .where(*filters)
                    .order_by(asc(ms.days_remaining), desc(ms.price * ms.avg_volume), ms.type_id)
                    .limit(clamped)
                )
            )
            type_ids = [r.type_id for r in rows]
            jita_by_id: dict[int, replica.JitaPrice] = {}
            if type_ids:
                jita_rows = await session.scalars(
                    select(replica.JitaPrice).where(replica.JitaPrice.type_id.in_(type_ids))
                )
                jita_by_id = {j.type_id: j for j in jita_rows}

            ts = await updated_at(session, "marketstats")
            items = []
            for r in rows:
                entry = _stat_dict(r)
                entry["daily_isk_volume"] = round(r.price * r.avg_volume, 2)
                jita = jita_by_id.get(r.type_id)
                entry["jita_sell_price"] = jita.sell_price if jita else None
                entry["jita_buy_price"] = jita.buy_price if jita else None
                items.append(entry)

            return {
                "updated_at": ts.isoformat() if ts else None,
                "max_days": max_days,
                "min_daily_volume": min_daily_volume,
                "total_matches": total,
                "returned": len(items),
                "items": items,
            }

    @mcp.tool()
    async def get_market_movers(
        recent_days: int = 7,
        baseline_days: int = 23,
        metric: MoverMetric = "price_change_pct",
        direction: MoverDirection = "both",
        min_recent_volume: int = 1,
        limit: int = 25,
    ) -> dict[str, Any]:
        """Detect unusual price changes or volume surges from daily market history.

        Compares the most recent `recent_days` window against the preceding `baseline_days` window.
        """
        require_feature("MARKETS")
        r_days = _clamp(recent_days, 1, 60)
        b_days = _clamp(baseline_days, 1, 365)
        clamped = _clamp(limit, 1, 100)
        mh = replica.MarketHistory

        async with open_session() as session:
            latest = await session.scalar(select(func.max(mh.date)))
            ts = await updated_at(session, "market_history")
            if latest is None:
                return {
                    "updated_at": ts.isoformat() if ts else None,
                    "recent_days": r_days,
                    "baseline_days": b_days,
                    "metric": metric,
                    "direction": direction,
                    "total_matches": 0,
                    "returned": 0,
                    "items": [],
                }

            recent_start = latest - dt.timedelta(days=r_days - 1)
            baseline_end = recent_start - dt.timedelta(days=1)
            baseline_start = baseline_end - dt.timedelta(days=b_days - 1)

            recent_rows = (
                await session.execute(
                    select(
                        mh.type_id,
                        func.max(mh.type_name),
                        func.avg(mh.average),
                        func.sum(mh.volume),
                        func.count(),
                    )
                    .where(mh.date >= recent_start, mh.date <= latest)
                    .group_by(mh.type_id)
                )
            ).all()

            baseline_rows = (
                await session.execute(
                    select(
                        mh.type_id,
                        func.avg(mh.average),
                        func.sum(mh.volume),
                        func.count(),
                    )
                    .where(mh.date >= baseline_start, mh.date <= baseline_end)
                    .group_by(mh.type_id)
                )
            ).all()

            baseline_by_id = {
                tid: (float(avg_p), int(vol), int(days_cnt))
                for tid, avg_p, vol, days_cnt in baseline_rows
                if avg_p is not None and vol is not None and days_cnt
            }

            movers: list[dict[str, Any]] = []
            for tid, t_name, r_avg_p, r_vol, r_cnt in recent_rows:
                if r_avg_p is None or r_vol is None or not r_cnt:
                    continue
                r_vol_int = int(r_vol)
                if r_vol_int < min_recent_volume:
                    continue
                base = baseline_by_id.get(tid)
                if base is None:
                    continue
                b_avg_p, b_vol, b_cnt = base
                if b_avg_p <= 0 or b_vol <= 0:
                    continue

                r_avg_p_f = float(r_avg_p)
                r_daily_vol = r_vol_int / r_cnt
                b_daily_vol = b_vol / b_cnt
                price_chg = round((r_avg_p_f - b_avg_p) / b_avg_p * 100, 2)
                vol_chg = round((r_daily_vol - b_daily_vol) / b_daily_vol * 100, 2)
                val = price_chg if metric == "price_change_pct" else vol_chg

                if direction == "up" and val <= 0:
                    continue
                if direction == "down" and val >= 0:
                    continue

                movers.append(
                    {
                        "type_id": int(tid),
                        "type_name": t_name,
                        "recent_avg_price": round(r_avg_p_f, 2),
                        "baseline_avg_price": round(b_avg_p, 2),
                        "price_change_pct": price_chg,
                        "recent_daily_volume": round(r_daily_vol, 2),
                        "baseline_daily_volume": round(b_daily_vol, 2),
                        "volume_change_pct": vol_chg,
                        "recent_days_observed": int(r_cnt),
                        "baseline_days_observed": b_cnt,
                    }
                )

            if direction == "up":
                movers.sort(key=lambda m: (-m[metric], m["type_id"]))
            elif direction == "down":
                movers.sort(key=lambda m: (m[metric], m["type_id"]))
            else:
                movers.sort(key=lambda m: (-abs(m[metric]), m["type_id"]))

            return {
                "updated_at": ts.isoformat() if ts else None,
                "recent_days": r_days,
                "baseline_days": b_days,
                "metric": metric,
                "direction": direction,
                "total_matches": len(movers),
                "returned": min(len(movers), clamped),
                "items": movers[:clamped],
            }

    @mcp.tool()
    async def price_items(items: list[PriceItemRequest]) -> dict[str, Any]:
        """Batch-price a list of items (by `type_id` or `type_name` and `quantity`).

        Compares local Winter Coalition market prices against Jita sell/buy prices and flags any
        item where the requested quantity exceeds current local stock. Max 200 items per call.
        """
        require_feature("MARKETS")
        if not items:
            raise ValueError("Provide at least one item to price")
        if len(items) > 200:
            raise ValueError("Maximum 200 items per price_items call")

        req_ids = {i.type_id for i in items if i.type_id is not None}
        req_names = {
            i.type_name.strip().lower() for i in items if i.type_id is None and i.type_name
        }

        async with open_session() as session:
            stats_by_id: dict[int, replica.MarketStat] = {}
            stats_by_name: dict[str, replica.MarketStat] = {}

            if req_ids:
                for row in await session.scalars(
                    select(replica.MarketStat).where(replica.MarketStat.type_id.in_(req_ids))
                ):
                    stats_by_id[row.type_id] = row
                    stats_by_name[row.type_name.lower()] = row

            if req_names:
                for row in await session.scalars(
                    select(replica.MarketStat).where(
                        func.lower(replica.MarketStat.type_name).in_(req_names)
                    )
                ):
                    stats_by_id[row.type_id] = row
                    stats_by_name[row.type_name.lower()] = row

            resolved_ids = set(stats_by_id) | req_ids
            jita_by_id: dict[int, replica.JitaPrice] = {}
            if resolved_ids:
                for j in await session.scalars(
                    select(replica.JitaPrice).where(replica.JitaPrice.type_id.in_(resolved_ids))
                ):
                    jita_by_id[j.type_id] = j

            priced: list[dict[str, Any]] = []
            total_local = 0.0
            total_jita_sell = 0.0
            total_jita_buy = 0.0
            missing_items = 0
            exceeding_stock = 0

            for req in items:
                stat: replica.MarketStat | None = None
                if req.type_id is not None:
                    stat = stats_by_id.get(req.type_id)
                elif req.type_name:
                    stat = stats_by_name.get(req.type_name.strip().lower())

                resolved_id = stat.type_id if stat else req.type_id
                jita = jita_by_id.get(resolved_id) if resolved_id is not None else None

                if stat is None and jita is None:
                    missing_items += 1
                    priced.append(
                        {
                            "type_id": req.type_id,
                            "type_name": req.type_name,
                            "quantity": req.quantity,
                            "found": False,
                            "local_unit_price": None,
                            "local_total": None,
                            "jita_sell_unit_price": None,
                            "jita_sell_total": None,
                            "jita_buy_unit_price": None,
                            "jita_buy_total": None,
                            "local_stock": None,
                            "exceeds_local_stock": None,
                        }
                    )
                    continue

                local_unit = stat.price if stat else None
                local_total = (
                    round(local_unit * req.quantity, 2) if local_unit is not None else None
                )
                jita_sell_unit = jita.sell_price if jita else None
                jita_sell_total = (
                    round(jita_sell_unit * req.quantity, 2) if jita_sell_unit is not None else None
                )
                jita_buy_unit = jita.buy_price if jita else None
                jita_buy_total = (
                    round(jita_buy_unit * req.quantity, 2) if jita_buy_unit is not None else None
                )
                local_stock = stat.total_volume_remain if stat else 0
                exceeds = req.quantity > local_stock

                if local_total is not None:
                    total_local += local_total
                if jita_sell_total is not None:
                    total_jita_sell += jita_sell_total
                if jita_buy_total is not None:
                    total_jita_buy += jita_buy_total
                if exceeds:
                    exceeding_stock += 1

                priced.append(
                    {
                        "type_id": resolved_id,
                        "type_name": stat.type_name if stat else req.type_name,
                        "quantity": req.quantity,
                        "found": True,
                        "local_unit_price": local_unit,
                        "local_total": local_total,
                        "jita_sell_unit_price": jita_sell_unit,
                        "jita_sell_total": jita_sell_total,
                        "jita_buy_unit_price": jita_buy_unit,
                        "jita_buy_total": jita_buy_total,
                        "local_stock": local_stock,
                        "exceeds_local_stock": exceeds,
                    }
                )

            markup = (
                round((total_local - total_jita_sell) / total_jita_sell * 100, 2)
                if total_jita_sell > 0 and total_local > 0
                else None
            )
            ts = await updated_at(session, "marketstats")
            return {
                "updated_at": ts.isoformat() if ts else None,
                "summary": {
                    "total_local_isk": round(total_local, 2),
                    "total_jita_sell_isk": round(total_jita_sell, 2),
                    "total_jita_buy_isk": round(total_jita_buy, 2),
                    "jita_sell_markup_pct": markup,
                    "missing_items": missing_items,
                    "items_exceeding_stock": exceeding_stock,
                },
                "items": priced,
            }
