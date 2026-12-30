"""Doctrine and fit readiness MCP tools (require the `DOCTRINES` feature)."""

from typing import Any

from mcp.server.fastmcp import FastMCP
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from wcapi.api import schemas
from wcapi.api.freshness import updated_at
from wcapi.api.routers import doctrines as doctrine_queries
from wcapi.db import replica
from wcapi.markets import PRIMARY
from wcapi.mcp.auth import open_session
from wcapi.mcp.tools._common import (
    MarketKey,
    clamp,
    gated_tool,
    iso,
    jita_prices,
    markup_pct,
    match_by_name,
)


async def _resolve_fit_id(session: AsyncSession, fit_id: int | None, fit_name: str | None) -> int:
    if fit_id is not None:
        return fit_id
    if not fit_name:
        raise ValueError("Provide either fit_id or fit_name")
    # A fit's name comes from ship_targets, falling back to doctrine_fits (as in _fit_status).
    target_names = dict(
        (await session.execute(select(replica.ShipTarget.fit_id, replica.ShipTarget.fit_name)))
        .tuples()
        .all()
    )
    names: dict[int, str] = {}
    for m in await doctrine_queries._memberships(session):
        names.setdefault(m.fit_id, target_names.get(m.fit_id) or m.fit_name)
    return match_by_name(names, fit_name, "Fit")


def _flag_matches(member_flag: str | None, wanted: str) -> bool:
    """A fit flagged "both" serves every market, as in wcmkts_new."""
    if not member_flag:
        return False
    flag = member_flag.lower()
    return flag == wanted or flag == "both"


def register(mcp: FastMCP) -> None:
    tool = gated_tool(mcp, "DOCTRINES")

    @tool
    async def list_doctrines(
        only_below_target: bool = False, market: MarketKey = PRIMARY
    ) -> dict[str, Any]:
        """List Winter Coalition doctrines with each fit's market stock and readiness.

        Set `only_below_target=True` to include only fits with a known target where
        `fits_on_mkt < target`.
        """
        async with open_session(market) as session:
            members = await doctrine_queries._memberships(session)
            grouped = doctrine_queries._by_doctrine(members)
            facts = await doctrine_queries._fit_facts(session, {m.fit_id for m in members})
            leads = await doctrine_queries._lead_ships(session, grouped)

            result_doctrines: list[schemas.Doctrine] = []
            for doctrine_id, (name, fits) in grouped.items():
                fit_models = [
                    schemas.DoctrineFit(
                        **doctrine_queries._fit_status(m, facts[m.fit_id]),
                        **doctrine_queries._membership_fields(m),
                    )
                    for m in fits
                ]
                if only_below_target:
                    fit_models = [
                        f
                        for f in fit_models
                        if f.target is not None
                        and f.fits_on_mkt is not None
                        and f.fits_on_mkt < f.target
                    ]
                    if not fit_models:
                        continue
                result_doctrines.append(
                    schemas.Doctrine(
                        doctrine_id=doctrine_id,
                        name=name,
                        lead_ship_type_id=leads.get(doctrine_id),
                        fits=fit_models,
                    )
                )

            body = schemas.DoctrineList(
                updated_at=await updated_at(session, "doctrines"),
                doctrines=result_doctrines,
            )
            return body.model_dump(mode="json")

    @tool
    async def get_doctrine(
        doctrine_id: int | None = None,
        name: str | None = None,
        market: MarketKey = PRIMARY,
    ) -> dict[str, Any]:
        """Get one doctrine with each fit's readiness and item-level market stock.

        Pass either `doctrine_id` or `name` (case-insensitive exact or substring match).
        """
        if doctrine_id is None and not name:
            raise ValueError("Provide either doctrine_id or name")

        async with open_session(market) as session:
            if doctrine_id is None:
                assert name is not None
                grouped = doctrine_queries._by_doctrine(
                    await doctrine_queries._memberships(session)
                )
                doctrine_id = match_by_name(
                    {d_id: d_name for d_id, (d_name, _) in grouped.items()}, name, "Doctrine"
                )

            members = await doctrine_queries._memberships(session, doctrine_id=doctrine_id)
            if not members:
                raise ValueError(f"Doctrine {doctrine_id} not found")
            resolved_name, fits = doctrine_queries._by_doctrine(members)[doctrine_id]
            fit_ids = {m.fit_id for m in fits}
            facts = await doctrine_queries._fit_facts(session, fit_ids)
            items = await doctrine_queries._items(session, fit_ids)
            leads = await doctrine_queries._lead_ships(session, [doctrine_id])
            body = schemas.DoctrineDetail(
                updated_at=await updated_at(session, "doctrines"),
                doctrine_id=doctrine_id,
                name=resolved_name,
                lead_ship_type_id=leads.get(doctrine_id),
                fits=[
                    schemas.DoctrineFitDetail(
                        **doctrine_queries._fit_status(m, facts[m.fit_id]),
                        **doctrine_queries._membership_fields(m),
                        items=items[m.fit_id],
                    )
                    for m in fits
                ],
            )
            return body.model_dump(mode="json")

    @tool
    async def get_fit(
        fit_id: int | None = None,
        fit_name: str | None = None,
        market: MarketKey = PRIMARY,
    ) -> dict[str, Any]:
        """Get one fit with its readiness, item stock, and the doctrines that use it.

        Pass either `fit_id` or `fit_name` (case-insensitive exact or substring match).
        """
        async with open_session(market) as session:
            resolved_fit_id = await _resolve_fit_id(session, fit_id, fit_name)
            members = await doctrine_queries._memberships(session, fit_id=resolved_fit_id)
            if not members:
                raise ValueError(f"Fit {resolved_fit_id} not found")
            by_doctrine = doctrine_queries._by_doctrine(members)
            # `members` holds only this fit's rows; the canonical name needs every row.
            names = await doctrine_queries._doctrine_names(session, by_doctrine)
            facts = await doctrine_queries._fit_facts(session, [resolved_fit_id])
            items = await doctrine_queries._items(session, [resolved_fit_id])
            body = schemas.FitDetail(
                **doctrine_queries._fit_status(members[0], facts[resolved_fit_id]),
                updated_at=await updated_at(session, "doctrines"),
                doctrines=[
                    schemas.FitDoctrine(
                        doctrine_id=d_id,
                        doctrine_name=names.get(d_id, d_name),
                        **doctrine_queries._membership_fields(d_fits[0]),
                    )
                    for d_id, (d_name, d_fits) in by_doctrine.items()
                ],
                items=items[resolved_fit_id],
            )
            return body.model_dump(mode="json")

    @tool
    async def get_doctrine_gaps(
        max_readiness_pct: int = 80,
        doctrine_id: int | None = None,
        limit: int = 25,
        market: MarketKey = PRIMARY,
    ) -> dict[str, Any]:
        """Find doctrine fits currently below target and their bottleneck items.

        Returns fits with a known target whose `readiness_pct <= max_readiness_pct`, ranked by
        lowest readiness first, along with the items limiting each fit and how many units are
        needed to reach target.
        """
        clamped_pct = clamp(max_readiness_pct, 0, 100)
        clamped_limit = clamp(limit, 1, 100)

        async with open_session(market) as session:
            members = await doctrine_queries._memberships(session, doctrine_id=doctrine_id)
            if not members:
                return {
                    "updated_at": iso(await updated_at(session, "doctrines")),
                    "max_readiness_pct": clamped_pct,
                    "total_gaps": 0,
                    "returned": 0,
                    "fits": [],
                }

            grouped = doctrine_queries._by_doctrine(members)
            fit_ids = {m.fit_id for m in members}
            facts = await doctrine_queries._fit_facts(session, fit_ids)
            items_by_fit = await doctrine_queries._items(session, fit_ids)

            # Deduplicate fits across doctrines while keeping which doctrines reference each fit.
            fit_doctrines: dict[int, list[dict[str, Any]]] = {}
            fit_rep: dict[int, Any] = {}
            for d_id, (d_name, d_fits) in grouped.items():
                for m in d_fits:
                    fit_rep.setdefault(m.fit_id, m)
                    fit_doctrines.setdefault(m.fit_id, []).append(
                        {"doctrine_id": d_id, "doctrine_name": d_name}
                    )

            gaps: list[dict[str, Any]] = []
            for f_id, rep in fit_rep.items():
                status = doctrine_queries._fit_status(rep, facts[f_id])
                target: int | None = status["target"]
                fits_on_mkt: int | None = status["fits_on_mkt"]
                pct: int | None = status["readiness_pct"]
                if target is None or fits_on_mkt is None or pct is None:
                    continue
                if pct > clamped_pct or fits_on_mkt >= target:
                    continue

                bottlenecks = []
                for item in sorted(items_by_fit[f_id], key=lambda i: (i.fits_on_mkt, i.type_id)):
                    if item.fits_on_mkt < target:
                        shortfall_fits = target - item.fits_on_mkt
                        bottlenecks.append(
                            {
                                "type_id": item.type_id,
                                "type_name": item.type_name,
                                "fit_qty": item.fit_qty,
                                "fits_on_mkt": item.fits_on_mkt,
                                "total_stock": item.total_stock,
                                "units_needed_for_target": shortfall_fits * item.fit_qty,
                                "price": item.price,
                                "days": item.days,
                            }
                        )

                gaps.append(
                    {
                        **status,
                        "shortfall_fits": target - fits_on_mkt,
                        "doctrines": fit_doctrines[f_id],
                        "bottleneck_items": bottlenecks,
                    }
                )

            gaps.sort(key=lambda g: (g["readiness_pct"], -g["shortfall_fits"], g["fit_id"]))
            return {
                "updated_at": iso(await updated_at(session, "doctrines")),
                "max_readiness_pct": clamped_pct,
                "total_gaps": len(gaps),
                "returned": min(len(gaps), clamped_limit),
                "fits": gaps[:clamped_limit],
            }

    @tool
    async def get_doctrine_item_demand(
        max_readiness_pct: int = 80,
        doctrine_id: int | None = None,
        market_flag: str | None = None,
        limit: int = 25,
        market: MarketKey = PRIMARY,
    ) -> dict[str, Any]:
        """Aggregate bottleneck item demand across all understocked doctrine fits.

        Considers fits whose readiness is `<= max_readiness_pct`. Shared modules, hulls, and
        charges are deduplicated by `type_id`. As in the wcmkts_new dashboard, `units_needed`
        is the largest shortfall of any one fit (`(target - item fits_on_mkt) * fit_qty`), not
        the sum: every fit draws on the same market stock. `market_flag` keeps fits flagged
        with that market or "both". Ranked by most fits bottlenecked, then highest estimated
        ISK value.
        """
        clamped_pct = clamp(max_readiness_pct, 0, 100)
        clamped_limit = clamp(limit, 1, 100)

        async with open_session(market) as session:
            members = await doctrine_queries._memberships(session, doctrine_id=doctrine_id)
            if market_flag is not None:
                wanted = market_flag.strip().lower()
                members = [m for m in members if _flag_matches(m.market_flag, wanted)]

            ts = iso(await updated_at(session, "doctrines"))
            if not members:
                return {
                    "updated_at": ts,
                    "max_readiness_pct": clamped_pct,
                    "total_items": 0,
                    "returned": 0,
                    "items": [],
                }

            fit_ids = {m.fit_id for m in members}
            facts = await doctrine_queries._fit_facts(session, fit_ids)
            items_by_fit = await doctrine_queries._items(session, fit_ids)

            fit_rep: dict[int, replica.DoctrineFit] = {}
            for m in members:
                fit_rep.setdefault(m.fit_id, m)

            demand: dict[int, dict[str, Any]] = {}
            for f_id, rep in fit_rep.items():
                status = doctrine_queries._fit_status(rep, facts[f_id])
                target: int | None = status["target"]
                fits_on_mkt: int | None = status["fits_on_mkt"]
                pct: int | None = status["readiness_pct"]
                if target is None or fits_on_mkt is None or pct is None:
                    continue
                if pct > clamped_pct or fits_on_mkt >= target:
                    continue

                for item in items_by_fit[f_id]:
                    if item.fits_on_mkt >= target:
                        continue
                    needed = (target - item.fits_on_mkt) * item.fit_qty
                    entry = demand.setdefault(
                        item.type_id,
                        {
                            "type_id": item.type_id,
                            "type_name": item.type_name,
                            "group_name": item.group_name,
                            "category_name": item.category_name,
                            "total_stock": item.total_stock,
                            "price": item.price,
                            "days": item.days,
                            "units_needed": 0,
                            "fits_bottlenecked": [],
                        },
                    )
                    entry["units_needed"] = max(entry["units_needed"], needed)
                    entry["fits_bottlenecked"].append(
                        {
                            "fit_id": f_id,
                            "fit_name": status["fit_name"],
                            "target": target,
                            "fit_qty": item.fit_qty,
                            "item_fits_on_mkt": item.fits_on_mkt,
                            "units_needed": needed,
                        }
                    )

            jita_by_id = await jita_prices(session, demand.keys())

            ranked: list[dict[str, Any]] = []
            for tid, entry in demand.items():
                price: float | None = entry["price"]
                est_isk = round(entry["units_needed"] * price, 2) if price is not None else None
                jita = jita_by_id.get(tid)
                entry["fits_bottlenecked_count"] = len(entry["fits_bottlenecked"])
                entry["estimated_isk_value"] = est_isk
                entry["jita_sell_price"] = jita.sell_price if jita else None
                ranked.append(entry)

            ranked.sort(
                key=lambda x: (
                    -x["fits_bottlenecked_count"],
                    -(x["estimated_isk_value"] or 0.0),
                    x["type_id"],
                )
            )
            return {
                "updated_at": ts,
                "max_readiness_pct": clamped_pct,
                "total_items": len(ranked),
                "returned": min(len(ranked), clamped_limit),
                "items": ranked[:clamped_limit],
            }

    @tool
    async def get_item_doctrine_usage(
        type_id: int | None = None,
        type_name: str | None = None,
        market: MarketKey = PRIMARY,
    ) -> dict[str, Any]:
        """Reverse lookup: find every doctrine and fit that uses a given item.

        Pass either `type_id` or exact `type_name` (case-insensitive). Reports whether the item
        is currently a bottleneck for each referencing fit.
        """
        if type_id is None and not type_name:
            raise ValueError("Provide either type_id or type_name")

        di = replica.DoctrineItem
        async with open_session(market) as session:
            if type_id is not None:
                q = select(di).where(di.type_id == type_id).order_by(di.fit_id, di.id)
            else:
                assert type_name is not None
                q = (
                    select(di)
                    .where(func.lower(di.type_name) == type_name.strip().lower())
                    .order_by(di.fit_id, di.id)
                )
            rows = list(await session.scalars(q))
            ts = iso(await updated_at(session, "doctrines"))
            if not rows:
                return {
                    "updated_at": ts,
                    "type_id": type_id,
                    "type_name": type_name,
                    "fit_count": 0,
                    "bottlenecked_fit_count": 0,
                    "fits": [],
                }

            resolved_type_id = rows[0].type_id
            resolved_type_name = rows[0].type_name
            fit_ids = {r.fit_id for r in rows}

            df = replica.DoctrineFit
            relevant_members = list(
                await session.scalars(
                    select(df)
                    .where(df.fit_id.in_(fit_ids))
                    .order_by(df.doctrine_id, df.fit_id, df.id)
                )
            )
            grouped = doctrine_queries._by_doctrine(relevant_members)
            # `relevant_members` holds only these fits' rows; the canonical name needs every row.
            names = await doctrine_queries._doctrine_names(session, grouped)
            facts = await doctrine_queries._fit_facts(session, fit_ids)

            fit_doctrines: dict[int, list[dict[str, Any]]] = {}
            fit_rep: dict[int, replica.DoctrineFit] = {}
            for d_id, (d_name, d_fits) in grouped.items():
                for m in d_fits:
                    fit_rep.setdefault(m.fit_id, m)
                    fit_doctrines.setdefault(m.fit_id, []).append(
                        {"doctrine_id": d_id, "doctrine_name": names.get(d_id, d_name)}
                    )

            usages: list[dict[str, Any]] = []
            for r in rows:
                rep = fit_rep.get(r.fit_id)
                f_fact = facts[r.fit_id]
                fit_name_resolved = f_fact.fit_name or (rep.fit_name if rep else r.ship_name)
                target = f_fact.target
                item_fits = int(r.fits_on_mkt)
                is_bottleneck = target is not None and item_fits < target
                usages.append(
                    {
                        "fit_id": r.fit_id,
                        "fit_name": fit_name_resolved,
                        "ship_name": f_fact.ship_name or r.ship_name,
                        "fit_qty": r.fit_qty,
                        "item_fits_on_mkt": item_fits,
                        "fit_fits_on_mkt": f_fact.fits_on_mkt,
                        "target": target,
                        "readiness_pct": doctrine_queries.readiness_pct(f_fact.fits_on_mkt, target),
                        "is_bottleneck": is_bottleneck,
                        "doctrines": fit_doctrines.get(r.fit_id, []),
                    }
                )

            return {
                "updated_at": ts,
                "type_id": resolved_type_id,
                "type_name": resolved_type_name,
                "total_stock": rows[0].total_stock,
                "price": rows[0].price,
                "fit_count": len(usages),
                "bottlenecked_fit_count": sum(1 for u in usages if u["is_bottleneck"]),
                "fits": usages,
            }

    @tool
    async def get_fit_cost(
        fit_id: int | None = None,
        fit_name: str | None = None,
        market: MarketKey = PRIMARY,
    ) -> dict[str, Any]:
        """Calculate the total ISK cost of one doctrine fit (hull + fittings), local vs. Jita.

        Pass either `fit_id` or `fit_name` (case-insensitive exact or substring match).
        `jita_sell_markup_pct` compares only items priced both locally and in Jita.
        """
        async with open_session(market) as session:
            resolved_fit_id = await _resolve_fit_id(session, fit_id, fit_name)
            members = await doctrine_queries._memberships(session, fit_id=resolved_fit_id)
            if not members:
                raise ValueError(f"Fit {resolved_fit_id} not found")
            facts = await doctrine_queries._fit_facts(session, [resolved_fit_id])
            fit_items = (await doctrine_queries._items(session, [resolved_fit_id]))[resolved_fit_id]
            status = doctrine_queries._fit_status(members[0], facts[resolved_fit_id])

            jita_by_id = await jita_prices(session, {item.type_id for item in fit_items})

            hull_local = 0.0
            fittings_local = 0.0
            total_jita_sell = 0.0
            total_jita_buy = 0.0
            matched_local = 0.0
            matched_jita_sell = 0.0
            missing_local = 0
            missing_jita = 0
            out_of_stock = 0
            breakdown: list[dict[str, Any]] = []

            for item in fit_items:
                is_hull = item.type_id == status["ship_type_id"]
                local_line = round(item.price * item.fit_qty, 2) if item.price is not None else None
                jita = jita_by_id.get(item.type_id)
                jita_sell_line = (
                    round(jita.sell_price * item.fit_qty, 2)
                    if jita and jita.sell_price is not None
                    else None
                )
                jita_buy_line = (
                    round(jita.buy_price * item.fit_qty, 2)
                    if jita and jita.buy_price is not None
                    else None
                )

                if local_line is None:
                    missing_local += 1
                elif is_hull:
                    hull_local += local_line
                else:
                    fittings_local += local_line

                if jita_sell_line is None:
                    missing_jita += 1
                else:
                    total_jita_sell += jita_sell_line
                if jita_buy_line is not None:
                    total_jita_buy += jita_buy_line
                if local_line is not None and jita_sell_line is not None:
                    matched_local += local_line
                    matched_jita_sell += jita_sell_line
                if item.total_stock < item.fit_qty:
                    out_of_stock += 1

                breakdown.append(
                    {
                        "type_id": item.type_id,
                        "type_name": item.type_name,
                        "is_hull": is_hull,
                        "fit_qty": item.fit_qty,
                        "local_unit_price": item.price,
                        "local_line_total": local_line,
                        "jita_sell_unit_price": jita.sell_price if jita else None,
                        "jita_sell_line_total": jita_sell_line,
                        "total_stock": item.total_stock,
                    }
                )

            total_local = round(hull_local + fittings_local, 2)
            total_jita_sell = round(total_jita_sell, 2)
            total_jita_buy = round(total_jita_buy, 2)
            breakdown.sort(key=lambda b: (-(b["local_line_total"] or 0.0), b["type_id"]))
            return {
                **status,
                "updated_at": iso(await updated_at(session, "doctrines")),
                "cost": {
                    "hull_local_isk": round(hull_local, 2),
                    "fittings_local_isk": round(fittings_local, 2),
                    "total_local_isk": total_local,
                    "total_jita_sell_isk": total_jita_sell,
                    "total_jita_buy_isk": total_jita_buy,
                    "jita_sell_markup_pct": markup_pct(matched_local, matched_jita_sell),
                    "items_missing_local_price": missing_local,
                    "items_missing_jita_price": missing_jita,
                    "items_out_of_stock": out_of_stock,
                },
                "items": breakdown,
            }
