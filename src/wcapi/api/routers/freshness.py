from fastapi import APIRouter, Request, Response
from sqlalchemy import select

from wcapi.api import schemas
from wcapi.api.auth import CurrentUser
from wcapi.api.caching import NOT_MODIFIED, cached, utc
from wcapi.api.deps import Session
from wcapi.api.freshness import SERVED_TABLES
from wcapi.db import replica

router = APIRouter(tags=["freshness"])


@router.get("/freshness", response_model=schemas.Freshness, responses=NOT_MODIFIED)
async def freshness(request: Request, response: Response, session: Session, _user: CurrentUser):
    """When each table the API serves was last refreshed upstream."""
    rows = await session.scalars(
        select(replica.UpdateLog)
        .where(replica.UpdateLog.table_name.in_(SERVED_TABLES))
        .order_by(replica.UpdateLog.table_name)
    )
    body = schemas.Freshness(
        tables=[
            schemas.TableFreshness(table=r.table_name, updated_at=utc(r.timestamp)) for r in rows
        ]
    )
    return cached(request, response, body) or body
