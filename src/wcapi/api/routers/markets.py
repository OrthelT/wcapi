from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import select

from wcapi.api import schemas
from wcapi.api.auth import require_feature
from wcapi.api.caching import cached as _cached
from wcapi.api.caching import utc as _utc
from wcapi.api.deps import Session
from wcapi.db import models

router = APIRouter(
    prefix="/markets",
    tags=["markets"],
    dependencies=[Depends(require_feature("MARKETS"))],
)


@router.get(
    "/regions",
    response_model=schemas.RegionList,
    responses={304: {"description": "Not modified"}},
)
async def list_regions(request: Request, response: Response, session: Session):
    rows = (
        await session.execute(
            select(models.Region)
            .where(models.Region.name.is_not(None))
            .order_by(models.Region.region_id)
        )
    ).scalars()
    regions = list(rows)
    body = schemas.RegionList(
        fetched_at=_utc(max(r.fetched_at for r in regions)) if regions else None,
        regions=[schemas.Region(region_id=r.region_id, name=r.name or "") for r in regions],
    )
    return _cached(request, response, body) or body


@router.get(
    "/regions/{region_id}/history",
    response_model=schemas.MarketHistory,
    responses={304: {"description": "Not modified"}, 404: {"description": "No data ingested"}},
)
async def region_history(
    region_id: int,
    type_id: Annotated[int, Query(description="Item type ID")],
    request: Request,
    response: Response,
    session: Session,
):
    q = (
        select(models.MarketHistory)
        .where(models.MarketHistory.region_id == region_id)
        .where(models.MarketHistory.type_id == type_id)
        .order_by(models.MarketHistory.date)
    )
    rows = list((await session.execute(q)).scalars())
    if not rows:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No history for this region/type")
    body = schemas.MarketHistory(
        region_id=region_id,
        type_id=type_id,
        fetched_at=_utc(max(r.fetched_at for r in rows)),
        history=[
            schemas.HistoryDay(
                date=r.date,
                average=r.average,
                highest=r.highest,
                lowest=r.lowest,
                order_count=r.order_count,
                volume=r.volume,
            )
            for r in rows
        ],
    )
    return _cached(request, response, body) or body
