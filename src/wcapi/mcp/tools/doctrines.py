"""Doctrine and fit readiness MCP tools (require the `DOCTRINES` feature)."""

from typing import Any

from mcp.server.fastmcp import FastMCP
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from wcapi.api import schemas
from wcapi.api.freshness import updated_at
from wcapi.api.routers import doctrines as doctrine_queries
from wcapi.db import replica
from wcapi.mcp.auth import open_session, require_feature


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(value, high))


async def _resolve_fit_id(session: AsyncSession, fit_id: int | None, fit_name: str | None) -> int:
    if fit_id is not None:
        return fit_id
    if not fit_name:
        raise ValueError("Provide either fit_id or fit_name")
    all_members = await doctrine_queries._memberships(session)
    all_facts = await doctrine_queries._fit_facts(session, {m.fit_id for m in all_members})
    seen: dict[int, str] = {}
    for m in all_members:
        seen.setdefault(m.fit_id, all_facts[m.fit_id].fit_name or m.fit_name)

    needle = fit_name.strip().lower()
    exact = [f_id for f_id, f_name in seen.items() if f_name.lower() == needle]
    if len(exact) == 1:
        return exact[0]
    partial = [(f_id, f_name) for f_id, f_name in seen.items() if needle in f_name.lower()]
    if not partial:
        raise ValueError(f"Fit matching {fit_name!r} not found")
    if len(partial) > 1:
        choices = ", ".join(f"{f_name} (id={f_id})" for f_id, f_name in partial[:10])
        raise ValueError(f"Multiple fits match {fit_name!r}: {choices}")
    return partial[0][0]


def register(mcp: FastMCP) -> None:
    @mcp.tool()
    async def list_doctrines(only_below_target: bool = False) -> dict[str, Any]:
        """List Winter Coalition doctrines with each fit's market stock and readiness.

        Set `only_below_target=True` to include only fits with a known target where
        `fits_on_mkt < target`.
        """
        require_feature("DOCTRINES")
        async with open_session() as session:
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

    @mcp.tool()
    async def get_doctrine(
        doctrine_id: int | None = None,
        name: str | None = None,
    ) -> dict[str, Any]:
        """Get one doctrine with each fit's readiness and item-level market stock.

        Pass either `doctrine_id` or `name` (case-insensitive exact or substring match).
        """
        require_feature("DOCTRINES")
        if doctrine_id is None and not name:
            raise ValueError("Provide either doctrine_id or name")

        async with open_session() as session:
            if doctrine_id is None:
                assert name is not None
                all_members = await doctrine_queries._memberships(session)
                grouped = doctrine_queries._by_doctrine(all_members)
                needle = name.strip().lower()
                exact = [d_id for d_id, (d_name, _) in grouped.items() if d_name.lower() == needle]
                if len(exact) == 1:
                    doctrine_id = exact[0]
                else:
                    partial = [
                        (d_id, d_name)
                        for d_id, (d_name, _) in grouped.items()
                        if needle in d_name.lower()
                    ]
                    if not partial:
                        raise ValueError(f"Doctrine matching {name!r} not found")
                    if len(partial) > 1:
                        choices = ", ".join(
                            f"{d_name} (id={d_id})" for d_id, d_name in partial[:10]
                        )
                        raise ValueError(f"Multiple doctrines match {name!r}: {choices}")
                    doctrine_id = partial[0][0]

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

    @mcp.tool()
    async def get_fit(
        fit_id: int | None = None,
        fit_name: str | None = None,
    ) -> dict[str, Any]:
        """Get one fit with its readiness, item stock, and the doctrines that use it.

        Pass either `fit_id` or `fit_name` (case-insensitive exact or substring match).
        """
        require_feature("DOCTRINES")
        async with open_session() as session:
            resolved_fit_id = await _resolve_fit_id(session, fit_id, fit_name)
            members = await doctrine_queries._memberships(session, fit_id=resolved_fit_id)
            if not members:
                raise ValueError(f"Fit {resolved_fit_id} not found")
            facts = await doctrine_queries._fit_facts(session, [resolved_fit_id])
            items = await doctrine_queries._items(session, [resolved_fit_id])
            body = schemas.FitDetail(
                **doctrine_queries._fit_status(members[0], facts[resolved_fit_id]),
                updated_at=await updated_at(session, "doctrines"),
                doctrines=[
                    schemas.FitDoctrine(
                        doctrine_id=d_id,
                        doctrine_name=d_name,
                        **doctrine_queries._membership_fields(d_fits[0]),
                    )
                    for d_id, (d_name, d_fits) in doctrine_queries._by_doctrine(members).items()
                ],
                items=items[resolved_fit_id],
            )
            return body.model_dump(mode="json")

    @mcp.tool()
    async def get_doctrine_gaps(
        max_readiness_pct: int = 80,
        doctrine_id: int | None = None,
        limit: int = 25,
    ) -> dict[str, Any]:
        """Find doctrine fits currently below target and their bottleneck items.

        Returns fits with a known target whose `readiness_pct <= max_readiness_pct`, ranked by
        lowest readiness first, along with the items limiting each fit and how many units are
        needed to reach target.
        """
        require_feature("DOCTRINES")
        clamped_pct = _clamp(max_readiness_pct, 0, 100)
        clamped_limit = _clamp(limit, 1, 100)

        async with open_session() as session:
            members = await doctrine_queries._memberships(session, doctrine_id=doctrine_id)
            if not members:
                ts = await updated_at(session, "doctrines")
                return {
                    "updated_at": ts.isoformat() if ts else None,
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
            ts = await updated_at(session, "doctrines")
            return {
                "updated_at": ts.isoformat() if ts else None,
                "max_readiness_pct": clamped_pct,
                "total_gaps": len(gaps),
                "returned": min(len(gaps), clamped_limit),
                "fits": gaps[:clamped_limit],
            }

    @mcp.tool()
    async def get_doctrine_item_demand(
        max_readiness_pct: int = 80,
        doctrine_id: int | None = None,
        market_flag: str | None = None,
        limit: int = 25,
    ) -> dict[str, Any]:
        """Aggregate bottleneck item demand across all understocked doctrine fits.

        Deduplicates shared modules, hulls, and charges by `type_id` and sums the units needed
        across fits whose readiness is `<= max_readiness_pct`, ranked by most fits bottlenecked
        then highest estimated ISK value.
        """
        require_feature("DOCTRINES")
        clamped_pct = _clamp(max_readiness_pct, 0, 100)
        clamped_limit = _clamp(limit, 1, 100)

        async with open_session() as session:
            members = await doctrine_queries._memberships(session, doctrine_id=doctrine_id)
            if market_flag is not None:
                flag_lower = market_flag.strip().lower()
                members = [
                    m for m in members if m.market_flag and m.market_flag.lower() == flag_lower
                ]

            ts = await updated_at(session, "doctrines")
            if not members:
                return {
                    "updated_at": ts.isoformat() if ts else None,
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
                            "total_units_needed": 0,
                            "fits_bottlenecked": [],
                        },
                    )
                    entry["total_units_needed"] += needed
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

            jita_by_id: dict[int, replica.JitaPrice] = {}
            if demand:
                for j in await session.scalars(
                    select(replica.JitaPrice).where(replica.JitaPrice.type_id.in_(demand))
                ):
                    jita_by_id[j.type_id] = j

            ranked: list[dict[str, Any]] = []
            for tid, entry in demand.items():
                price: float | None = entry["price"]
                est_isk = (
                    round(entry["total_units_needed"] * price, 2) if price is not None else None
                )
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
                "updated_at": ts.isoformat() if ts else None,
                "max_readiness_pct": clamped_pct,
                "total_items": len(ranked),
                "returned": min(len(ranked), clamped_limit),
                "items": ranked[:clamped_limit],
            }

    @mcp.tool()
    async def get_item_doctrine_usage(
        type_id: int | None = None,
        type_name: str | None = None,
    ) -> dict[str, Any]:
        """Reverse lookup: find every doctrine and fit that uses a given item.

        Pass either `type_id` or exact `type_name` (case-insensitive). Reports whether the item
        is currently a bottleneck for each referencing fit.
        """
        require_feature("DOCTRINES")
        if type_id is None and not type_name:
            raise ValueError("Provide either type_id or type_name")

        di = replica.DoctrineItem
        async with open_session() as session:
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
            ts = await updated_at(session, "doctrines")
            if not rows:
                return {
                    "updated_at": ts.isoformat() if ts else None,
                    "type_id": type_id,
                    "type_name": type_name,
                    "fit_count": 0,
                    "bottlenecked_fit_count": 0,
                    "fits": [],
                }

            resolved_type_id = rows[0].type_id
            resolved_type_name = rows[0].type_name
            fit_ids = {r.fit_id for r in rows}

            all_members = await doctrine_queries._memberships(session)
            relevant_members = [m for m in all_members if m.fit_id in fit_ids]
            grouped = doctrine_queries._by_doctrine(relevant_members)
            facts = await doctrine_queries._fit_facts(session, fit_ids)

            fit_doctrines: dict[int, list[dict[str, Any]]] = {}
            fit_rep: dict[int, replica.DoctrineFit] = {}
            for d_id, (d_name, d_fits) in grouped.items():
                for m in d_fits:
                    fit_rep.setdefault(m.fit_id, m)
                    fit_doctrines.setdefault(m.fit_id, []).append(
                        {"doctrine_id": d_id, "doctrine_name": d_name}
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
                "updated_at": ts.isoformat() if ts else None,
                "type_id": resolved_type_id,
                "type_name": resolved_type_name,
                "total_stock": rows[0].total_stock,
                "price": rows[0].price,
                "fit_count": len(usages),
                "bottlenecked_fit_count": sum(1 for u in usages if u["is_bottleneck"]),
                "fits": usages,
            }

    @mcp.tool()
    async def get_fit_cost(
        fit_id: int | None = None,
        fit_name: str | None = None,
    ) -> dict[str, Any]:
        """Calculate the total ISK cost of one doctrine fit (hull + fittings), local vs. Jita.

        Pass either `fit_id` or `fit_name` (case-insensitive exact or substring match).
        """
        require_feature("DOCTRINES")
        async with open_session() as session:
            resolved_fit_id = await _resolve_fit_id(session, fit_id, fit_name)
            members = await doctrine_queries._memberships(session, fit_id=resolved_fit_id)
            if not members:
                raise ValueError(f"Fit {resolved_fit_id} not found")
            facts = await doctrine_queries._fit_facts(session, [resolved_fit_id])
            fit_items = (await doctrine_queries._items(session, [resolved_fit_id]))[resolved_fit_id]
            status = doctrine_queries._fit_status(members[0], facts[resolved_fit_id])

            type_ids = {item.type_id for item in fit_items}
            jita_by_id: dict[int, replica.JitaPrice] = {}
            if type_ids:
                for j in await session.scalars(
                    select(replica.JitaPrice).where(replica.JitaPrice.type_id.in_(type_ids))
                ):
                    jita_by_id[j.type_id] = j

            hull_local = 0.0
            fittings_local = 0.0
            total_jita_sell = 0.0
            total_jita_buy = 0.0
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
            markup = (
                round((total_local - total_jita_sell) / total_jita_sell * 100, 2)
                if total_jita_sell > 0 and total_local > 0
                else None
            )
            breakdown.sort(key=lambda b: (-(b["local_line_total"] or 0.0), b["type_id"]))
            ts = await updated_at(session, "doctrines")
            return {
                **status,
                "updated_at": ts.isoformat() if ts else None,
                "cost": {
                    "hull_local_isk": round(hull_local, 2),
                    "fittings_local_isk": round(fittings_local, 2),
                    "total_local_isk": total_local,
                    "total_jita_sell_isk": total_jita_sell,
                    "total_jita_buy_isk": total_jita_buy,
                    "jita_sell_markup_pct": markup,
                    "items_missing_local_price": missing_local,
                    "items_missing_jita_price": missing_jita,
                    "items_out_of_stock": out_of_stock,
                },
                "items": breakdown,
            }
