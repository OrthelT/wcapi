"""The doctrine Hit List, matching the Hit List page of wcmkts_new (`services/hit_list_service.py`
and `pages/hit_list.py`): for each item the market's doctrine fits use, the units missing to
reach the doctrine target and the units missing to hold a number of days of sales.

* Only fits whose doctrine_fits.market_flag is the market's key or "both" count, and only fits
  with a ship_targets row: a fit without one has no target.
* Fits draw on the same market stock, so an item's target is its largest requirement
  (fit_qty × target) among the fits in scope, not the sum.
* Stock is marketstats.total_volume_remain; an item with no row has nothing on sale. A faction
  module in a module_equivalents group has the stock of the whole group.
* Daily sales are the market_history volume of the last 30 days, divided by 30.
"""

import datetime as dt
import logging
import math
from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from wcapi.api import schemas
from wcapi.api.auth import require_feature
from wcapi.api.caching import NOT_MODIFIED, cached
from wcapi.api.deps import Databases, MarketQuery, Session
from wcapi.api.freshness import updated_at
from wcapi.api.routers import doctrines as doctrine_queries
from wcapi.db import replica
from wcapi.db.markets import MarketDatabases
from wcapi.db.sde import SdeType
from wcapi.markets import PRIMARY

log = logging.getLogger("wcapi.api")

router = APIRouter(tags=["doctrines"], dependencies=[Depends(require_feature("DOCTRINES"))])

Show = Literal["needs", "target", "coverage", "all"]
Source = Literal["all", "buildable", "faction_meta"]
Urgency = Literal["all", "critical", "understocked", "healthy"]

# wcmkts_new's settings.toml: [hit_list] default_coverage_days, and [pricer] stock_critical_pct
# and stock_healthy_min_pct. Keep them equal to the app's.
DEFAULT_COVERAGE_DAYS = 14
MAX_COVERAGE_DAYS = 90
CRITICAL_BELOW_PCT = 20
HEALTHY_FROM_PCT = 80
SALES_WINDOW_DAYS = 30


class HitListUnavailable(Exception):
    """Market stock cannot be read, so no shortfall can be stated. The message is meant for the
    caller."""


@dataclass(frozen=True)
class HitListFilters:
    """The filters of the Hit List page. The defaults are the page's."""

    doctrine_id: int | None = None
    fit_id: int | None = None
    type_ids: Collection[int] = ()
    search: str | None = None
    categories: Collection[str] = ()
    coverage_days: int = DEFAULT_COVERAGE_DAYS
    show: Show = "needs"
    source: Source = "all"
    urgency: Urgency = "all"
    basis: schemas.HitListBasis = "max"
    include_fits: bool = False


@dataclass(frozen=True)
class _Requirement:
    """One item of one fit that has a target."""

    fit_id: int
    fit_name: str
    ship_type_id: int
    ship_name: str
    type_id: int
    type_name: str
    group_name: str | None
    category_name: str | None
    fit_qty: int
    target: int

    @property
    def required_qty(self) -> int:
        return self.fit_qty * self.target


def urgency_band(target_pct: float | None) -> schemas.HitListUrgency | None:
    """Classify the value the response shows, so that 79.996 (shown as 80.0) is healthy."""
    if target_pct is None:
        return None
    shown = round(target_pct, 2)
    if shown < CRITICAL_BELOW_PCT:
        return "critical"
    return "understocked" if shown < HEALTHY_FROM_PCT else "healthy"


def coverage_need(avg_daily: float, coverage_days: int, stock: int) -> int:
    # Round before ceil: 31 / 30 * 30 is 31.000000000000004 in floating point.
    return max(math.ceil(round(avg_daily * coverage_days, 6)) - stock, 0)


def _fits_supplied(stock: int, fit_qty: int) -> int | None:
    return stock // fit_qty if fit_qty > 0 else None


async def _requirements(session: AsyncSession, fit_ids: Collection[int]) -> list[_Requirement]:
    targets = {
        fit_id: (fit_name, ship_target)
        for fit_id, fit_name, ship_target in await session.execute(
            select(
                replica.ShipTarget.fit_id,
                replica.ShipTarget.fit_name,
                replica.ShipTarget.ship_target,
            ).where(replica.ShipTarget.fit_id.in_(fit_ids))
        )
    }
    rows = await session.scalars(
        select(replica.DoctrineItem)
        .where(replica.DoctrineItem.fit_id.in_(targets))
        .order_by(replica.DoctrineItem.id)
    )
    return [
        _Requirement(
            fit_id=r.fit_id,
            fit_name=targets[r.fit_id][0],
            ship_type_id=r.ship_id,
            ship_name=r.ship_name,
            type_id=r.type_id,
            type_name=r.type_name,
            group_name=r.group_name,
            category_name=r.category_name,
            fit_qty=r.fit_qty,
            target=targets[r.fit_id][1],
        )
        for r in rows
    ]


async def _stock(session: AsyncSession) -> dict[int, int]:
    """Units on sale by type ID. A type in a module_equivalents group has the group's total."""
    stats = replica.MarketStat
    stock = {
        type_id: units
        for type_id, units in await session.execute(
            select(stats.type_id, stats.total_volume_remain)
        )
    }
    if not stock:
        # An empty marketstats table would report every item as out of stock.
        raise HitListUnavailable("Market stock cannot be read. Try again later.")

    equivalents = replica.ModuleEquivalent
    groups: dict[int, list[int]] = defaultdict(list)
    for group_id, type_id in await session.execute(
        select(equivalents.equiv_group_id, equivalents.type_id).order_by(
            equivalents.equiv_group_id, equivalents.id
        )
    ):
        groups[group_id].append(type_id)
    totals = {
        type_id: sum(stock.get(member, 0) for member in members)
        for members in groups.values()
        for type_id in members
    }
    return {**stock, **totals}


async def _avg_daily_sales(
    session: AsyncSession, type_ids: Collection[int]
) -> dict[int, float] | None:
    """Average daily sales by type ID, or None when the market has no sales to go by. A type
    absent from the result sold nothing."""
    history = replica.MarketHistory
    cutoff = dt.datetime.now(dt.UTC).replace(tzinfo=None) - dt.timedelta(days=SALES_WINDOW_DAYS)
    rows = await session.execute(
        select(history.type_id, func.sum(history.volume))
        # Upstream stores type_id as text.
        .where(history.type_id.in_([str(t) for t in type_ids]), history.date >= cutoff)
        .group_by(history.type_id)
    )
    sales = {int(type_id): volume / SALES_WINDOW_DAYS for type_id, volume in rows}
    return sales or None


async def _buildable_flags(
    databases: MarketDatabases, type_ids: Collection[int]
) -> dict[int, bool]:
    """`sdetypes.is_buildable` by type ID. Empty without a readable SDE replica."""
    session = databases.sde_session()
    if session is None:
        return {}
    try:
        async with session:
            rows = await session.execute(
                select(SdeType.type_id, SdeType.is_buildable).where(
                    SdeType.type_id.in_(type_ids), SdeType.is_buildable.is_not(None)
                )
            )
            return {type_id: flag for type_id, flag in rows}
    except SQLAlchemyError:
        log.exception("cannot read is_buildable from the SDE replica")
        return {}


def _matches(item: schemas.HitListItem, filters: HitListFilters) -> bool:
    """Every filter except `show`. An item with no is_buildable flag is in neither source."""
    if filters.type_ids and item.type_id not in filters.type_ids:
        return False
    if filters.source != "all" and item.is_buildable is not (filters.source == "buildable"):
        return False
    if filters.categories and (item.category_name or "").casefold() not in {
        c.strip().casefold() for c in filters.categories
    }:
        return False
    search = (filters.search or "").strip().casefold()
    if search and search not in item.type_name.casefold():
        return False
    return filters.urgency == "all" or item.urgency == filters.urgency


def _shown(item: schemas.HitListItem, show: Show) -> bool:
    if show == "target":
        return item.need_target > 0
    if show == "coverage":
        return (item.need_coverage or 0) > 0
    return show == "all" or item.need_target > 0 or (item.need_coverage or 0) > 0


async def read_hit_list(
    session: AsyncSession, databases: MarketDatabases, market: str, filters: HitListFilters
) -> schemas.HitList:
    """The Hit List of `market`, whose replica `session` reads. Raises HitListUnavailable."""
    members = await doctrine_queries._memberships(session)
    market_fit_ids = {
        m.fit_id for m in members if (m.market_flag or "").lower() in (market.lower(), "both")
    }
    # Stock, sales and is_buildable are read for every item of the market, whatever the scope,
    # so that `sales_known` and `buildable_known` do not depend on the filters.
    requirements = await _requirements(session, market_fit_ids)
    type_ids = {r.type_id for r in requirements}
    stock = await _stock(session) if requirements else {}
    sales = await _avg_daily_sales(session, type_ids) if requirements else {}
    buildable = await _buildable_flags(databases, type_ids) if requirements else {}
    sales_known = sales is not None
    basis = filters.basis if sales_known else "target"

    by_doctrine = doctrine_queries._by_doctrine(members)
    if filters.doctrine_id is not None:
        _, doctrine_fits = by_doctrine.get(filters.doctrine_id, ("", []))
        in_doctrine = {m.fit_id for m in doctrine_fits}
        requirements = [r for r in requirements if r.fit_id in in_doctrine]
    if filters.fit_id is not None:
        requirements = [r for r in requirements if r.fit_id == filters.fit_id]

    # A fit's scarcest item decides how many complete fits the market supports.
    fits_available: dict[int, int] = {}
    for r in requirements:
        supplied = _fits_supplied(stock.get(r.type_id, 0), r.fit_qty)
        if supplied is not None:
            fits_available[r.fit_id] = min(supplied, fits_available.get(r.fit_id, supplied))

    fit_doctrines: dict[int, list[schemas.FitDoctrine]] = defaultdict(list)
    if filters.include_fits:
        for doctrine_id, (name, doctrine_fits) in by_doctrine.items():
            for m in doctrine_fits:
                fit_doctrines[m.fit_id].append(
                    schemas.FitDoctrine(
                        doctrine_id=doctrine_id,
                        doctrine_name=name,
                        **doctrine_queries._membership_fields(m),
                    )
                )

    by_item: dict[int, list[_Requirement]] = defaultdict(list)
    for r in sorted(requirements, key=lambda r: -r.required_qty):
        by_item[r.type_id].append(r)

    ranked: list[tuple[tuple[bool, float, int], schemas.HitListItem]] = []
    for type_id, uses in by_item.items():
        first = uses[0]
        units = stock.get(type_id, 0)
        target_qty = first.required_qty
        target_pct = units / target_qty * 100 if target_qty > 0 else None
        need_target = max(target_qty - units, 0)
        avg_daily = sales.get(type_id, 0.0) if sales is not None else None
        need_coverage = (
            coverage_need(avg_daily, filters.coverage_days, units)
            if avg_daily is not None
            else None
        )
        needs = {
            "max": max(need_target, need_coverage or 0),
            "target": need_target,
            "coverage": need_coverage or 0,
        }
        ships = dict.fromkeys((r.ship_name, fits_available.get(r.fit_id)) for r in uses)
        item = schemas.HitListItem(
            type_id=type_id,
            type_name=first.type_name,
            group_name=first.group_name,
            category_name=first.category_name,
            is_buildable=buildable.get(type_id),
            urgency=urgency_band(target_pct),
            stock=units,
            target_qty=target_qty,
            target_pct=round(target_pct, 2) if target_pct is not None else None,
            days_remaining=round(units / avg_daily, 2) if avg_daily else None,
            need_target=need_target,
            need_coverage=need_coverage,
            buy_qty=needs[basis],
            fit_count=len({r.fit_id for r in uses}),
            ships=[
                schemas.HitListShip(ship_name=name, fits_available=available)
                for name, available in ships
            ],
            fits=None,
        )
        if not _matches(item, filters):
            continue
        if filters.include_fits:
            item.fits = [_fit(r, units, fits_available, fit_doctrines) for r in uses]
        # Lowest percent of target first, on the exact value; then the largest need.
        ranked.append(((target_pct is None, target_pct or 0.0, -needs["max"]), item))

    # Ties keep the largest requirement first.
    ranked.sort(key=lambda pair: pair[0])
    items = [item for _, item in ranked]
    return schemas.HitList(
        updated_at=await updated_at(session, "marketstats"),
        coverage_days=filters.coverage_days,
        basis=basis,
        sales_known=sales_known,
        buildable_known=bool(buildable) or not type_ids,
        summary=schemas.HitListSummary(
            items=len(items),
            below_target=sum(i.need_target > 0 for i in items),
            under_coverage=(
                sum((i.need_coverage or 0) > 0 for i in items) if sales_known else None
            ),
            out_of_stock=sum(i.stock == 0 for i in items),
        ),
        items=[i for i in items if _shown(i, filters.show)],
    )


def _fit(
    r: _Requirement,
    units: int,
    fits_available: dict[int, int],
    fit_doctrines: dict[int, list[schemas.FitDoctrine]],
) -> schemas.HitListFit:
    supplied = _fits_supplied(units, r.fit_qty)
    return schemas.HitListFit(
        fit_id=r.fit_id,
        fit_name=r.fit_name,
        ship_type_id=r.ship_type_id,
        ship_name=r.ship_name,
        doctrines=fit_doctrines[r.fit_id],
        fit_qty=r.fit_qty,
        target=r.target,
        required_qty=r.required_qty,
        fits_supplied=supplied,
        fits_available=fits_available.get(r.fit_id),
        cover_pct=(
            round(min(supplied / r.target * 100, 100), 2)
            if supplied is not None and r.target > 0
            else None
        ),
    )


@router.get("/hit-list", response_model=schemas.HitList, responses=NOT_MODIFIED)
async def get_hit_list(
    request: Request,
    response: Response,
    session: Session,
    databases: Databases,
    market: MarketQuery = PRIMARY,
    doctrine_id: Annotated[
        int | None, Query(description="Only the fits of this doctrine; default every doctrine.")
    ] = None,
    fit_id: Annotated[int | None, Query(description="Only this fit; default every fit.")] = None,
    type_id: Annotated[
        list[int] | None, Query(description="Only these items. Repeat for several.")
    ] = None,
    search: Annotated[
        str | None, Query(description="Only items whose name contains this text, in any case.")
    ] = None,
    category: Annotated[
        list[str] | None,
        Query(description="Only items of these categories, by name (`Ship`, `Module`). Repeat."),
    ] = None,
    coverage_days: Annotated[
        int,
        Query(
            ge=1,
            le=MAX_COVERAGE_DAYS,
            description="Days of sales the stock should last. The app offers 7, 14 and 30.",
        ),
    ] = DEFAULT_COVERAGE_DAYS,
    show: Annotated[
        Show,
        Query(
            description=(
                "`needs`: items below target or under coverage_days of stock. `target`: below "
                "target. `coverage`: under coverage_days of stock. `all`: every item."
            )
        ),
    ] = "needs",
    source: Annotated[
        Source,
        Query(
            description=(
                "`buildable`: items a blueprint makes. `faction_meta`: items that cannot be "
                "built, such as faction, deadspace and named meta items."
            )
        ),
    ] = "all",
    urgency: Annotated[
        Urgency,
        Query(
            description=(
                "Only items whose stock is this share of target_qty. `critical`: below 20%. "
                "`understocked`: below 80%. `healthy`: 80% or more."
            )
        ),
    ] = "all",
    basis: Annotated[
        schemas.HitListBasis,
        Query(
            description=(
                "What buy_qty holds. `target`: need_target. `coverage`: need_coverage. `max`: "
                "the larger of both."
            )
        ),
    ] = "max",
    include_fits: Annotated[
        bool, Query(description="Include `fits`, every fit that uses the item, in each item.")
    ] = False,
):
    """The doctrine Hit List: what the market is missing to reach doctrine targets and to cover
    the coming days of sales. The parameters are the filters of the app's Hit List page, with the
    page's defaults; different filters must all match."""
    filters = HitListFilters(
        doctrine_id=doctrine_id,
        fit_id=fit_id,
        type_ids=type_id or (),
        search=search,
        categories=category or (),
        coverage_days=coverage_days,
        show=show,
        source=source,
        urgency=urgency,
        basis=basis,
        include_fits=include_fits,
    )
    try:
        body = await read_hit_list(session, databases, market, filters)
    except HitListUnavailable as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from None
    return cached(request, response, body) or body
