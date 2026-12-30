"""Freshness MCP tool (available to any valid bearer token)."""

from typing import Any

from mcp.server.fastmcp import FastMCP
from sqlalchemy import select

from wcapi.api import schemas
from wcapi.api.caching import utc
from wcapi.api.freshness import SERVED_TABLES
from wcapi.db import replica
from wcapi.markets import PRIMARY
from wcapi.mcp.auth import open_session
from wcapi.mcp.tools._common import MarketKey, gated_tool


def register(mcp: FastMCP) -> None:
    @gated_tool(mcp, None)
    async def get_freshness(market: MarketKey = PRIMARY) -> dict[str, Any]:
        """Return when each Winter Coalition market and doctrine table was last updated upstream."""
        async with open_session(market) as session:
            rows = await session.scalars(
                select(replica.UpdateLog)
                .where(replica.UpdateLog.table_name.in_(SERVED_TABLES))
                .order_by(replica.UpdateLog.table_name)
            )
            body = schemas.Freshness(
                tables=[
                    schemas.TableFreshness(table=r.table_name, updated_at=utc(r.timestamp))
                    for r in rows
                ]
            )
            return body.model_dump(mode="json")
