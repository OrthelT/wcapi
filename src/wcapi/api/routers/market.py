import datetime as dt
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import func, select

from wcapi.api import schemas
from wcapi.api.auth import require_feature
from wcapi.api.caching import NOT_MODIFIED, cached, utc, utc_or_none
from wcapi.api.deps import Session
from wcapi.api.freshness import updated_at
from wcapi.db import replica

router = APIRouter(
    prefix="/market",
    tags=["market"],
    dependencies=[Depends(require_feature("MARKETS"))],
)

IdFilter = Annotated[list[int] | None, Query()]


def _stat(row: replica.MarketStat) -> schemas.MarketStat:
    return schemas.MarketStat.model_validate(row, from_attributes=True)


@router.get("/stats", response_model=schemas.MarketStatList, responses=NOT_MODIFIED)
async def list_stats(
    request: Request,
    response: Response,
    session: Session,
    category_id: IdFilter = None,
    group_id: IdFilter = None,
    type_id: IdFilter = None,
):
    """Market stats for every tracked type. Repeat a filter to match any of its values;
    different filters must all match."""
    q = select(replica.MarketStat).order_by(replica.MarketStat.type_id)
    if category_id:
        q = q.where(replica.MarketStat.category_id.in_(category_id))
    if group_id:
        q = q.where(replica.MarketStat.group_id.in_(group_id))
    if type_id:
        q = q.where(replica.MarketStat.type_id.in_(type_id))
    rows = await session.scalars(q)
    body = schemas.MarketStatList(
        updated_at=await updated_at(session, "marketstats"),
        items=[_stat(r) for r in rows],
    )
    return cached(request, response, body) or body


@router.get(
    "/stats/{type_id}",
    response_model=schemas.MarketStatDetail,
    responses={**NOT_MODIFIED, 404: {"description": "Type not tracked"}},
)
async def get_stat(type_id: int, request: Request, response: Response, session: Session):
    row = await session.get(replica.MarketStat, type_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Type not tracked")
    jita = await session.get(replica.JitaPrice, type_id)
    body = schemas.MarketStatDetail(
        **_stat(row).model_dump(),
        updated_at=await updated_at(session, "marketstats"),
        jita=schemas.JitaPrice(
            sell_price=jita.sell_price,
            buy_price=jita.buy_price,
            updated_at=utc_or_none(jita.last_updated),
        )
        if jita
        else None,
    )
    return cached(request, response, body) or body


def _order(row: replica.MarketOrder) -> schemas.Order:
    return schemas.Order(
        order_id=row.order_id,
        price=row.price,
        volume_remain=row.volume_remain,
        issued=utc(row.issued),
        duration=row.duration,
    )


@router.get("/orders/{type_id}", response_model=schemas.OrderBook, responses=NOT_MODIFIED)
async def get_orders(
    type_id: int,
    request: Request,
    response: Response,
    session: Session,
    side: Annotated[
        Literal["sell", "buy"] | None, Query(description="Only this side; default both.")
    ] = None,
):
    """Open orders for one type. A type with no orders returns empty lists."""
    orders = replica.MarketOrder
    q = select(orders).where(orders.type_id == type_id)
    if side is not None:
        q = q.where(orders.is_buy_order == (side == "buy"))
    rows = list(await session.scalars(q))
    sells = sorted((r for r in rows if not r.is_buy_order), key=lambda r: (r.price, r.order_id))
    buys = sorted((r for r in rows if r.is_buy_order), key=lambda r: (-r.price, r.order_id))
    body = schemas.OrderBook(
        type_id=type_id,
        updated_at=await updated_at(session, "marketorders"),
        sell=[_order(r) for r in sells] if side in (None, "sell") else None,
        buy=[_order(r) for r in buys] if side in (None, "buy") else None,
    )
    return cached(request, response, body) or body


@router.get("/history/{type_id}", response_model=schemas.ReplicaHistory, responses=NOT_MODIFIED)
async def get_history(
    type_id: int,
    request: Request,
    response: Response,
    session: Session,
    days: Annotated[
        int, Query(ge=1, le=730, description="Days of history, ending at the latest day.")
    ] = 30,
):
    """Daily history for one type. The window ends at the latest day upstream has loaded
    (usually yesterday), not today. A type with no history returns an empty list."""
    history = replica.MarketHistory
    latest = await session.scalar(select(func.max(history.date)))
    rows: list[replica.MarketHistory] = []
    if latest is not None:
        start = latest - dt.timedelta(days=days - 1)
        rows = list(
            await session.scalars(
                select(history)
                # Upstream stores type_id as text.
                .where(history.type_id == str(type_id), history.date >= start)
                .order_by(history.date)
            )
        )
    body = schemas.ReplicaHistory(
        type_id=type_id,
        updated_at=await updated_at(session, "market_history"),
        history=[
            schemas.ReplicaHistoryDay(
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
    return cached(request, response, body) or body


@router.get("/watchlist", response_model=schemas.Watchlist, responses=NOT_MODIFIED)
async def get_watchlist(request: Request, response: Response, session: Session):
    """Types the market tracks."""
    rows = await session.scalars(
        select(replica.WatchlistItem).order_by(replica.WatchlistItem.type_id)
    )
    body = schemas.Watchlist(
        items=[schemas.TypeInfo.model_validate(r, from_attributes=True) for r in rows]
    )
    return cached(request, response, body) or body
