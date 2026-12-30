from fastapi import APIRouter, Request, Response

from wcapi.api import schemas
from wcapi.api.auth import CurrentUser
from wcapi.api.caching import NOT_MODIFIED, cached
from wcapi.markets import Market

router = APIRouter(tags=["markets"])


def market_list(markets: dict[str, Market]) -> schemas.MarketList:
    return schemas.MarketList(
        markets=[
            schemas.Market(
                market=key,
                name=m.name,
                short_name=m.short_name,
                region_id=m.region_id,
                system_id=m.system_id,
                structure_id=m.structure_id,
            )
            for key, m in markets.items()
        ]
    )


@router.get("/markets", response_model=schemas.MarketList, responses=NOT_MODIFIED)
async def list_markets(request: Request, response: Response, _user: CurrentUser):
    """The markets this API serves. Every other endpoint reads the `primary` market unless
    `market` names another one."""
    body = market_list(request.app.state.databases.markets)
    return cached(request, response, body) or body
