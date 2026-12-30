from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, HTTPException, Query, Request, status
from fastapi.exceptions import RequestValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from wcapi.api.caching import Responses
from wcapi.db.markets import MarketDatabases, MarketNotReady, UnknownMarket
from wcapi.markets import PRIMARY

MARKET_NOT_READY: Responses = {503: {"description": "This market has no data yet"}}


async def get_session(
    request: Request,
    market: Annotated[
        str, Query(description="Market to read: a `market` value from `/api/markets`.")
    ] = PRIMARY,
) -> AsyncIterator[AsyncSession]:
    databases: MarketDatabases = request.app.state.databases
    try:
        session = databases.session(market)
    except UnknownMarket as exc:
        # The same 422 body as any other query parameter with a bad value.
        raise RequestValidationError(
            [{"type": "value_error", "loc": ("query", "market"), "msg": str(exc), "input": market}]
        ) from None
    except MarketNotReady as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from None
    async with session:
        yield session


Session = Annotated[AsyncSession, Depends(get_session)]
