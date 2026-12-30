"""Market list MCP tool (available to any valid bearer token)."""

from typing import Any

from mcp.server.fastmcp import FastMCP

from wcapi.api.routers.markets import market_list
from wcapi.mcp.auth import current_databases
from wcapi.mcp.tools._common import gated_tool


def register(mcp: FastMCP) -> None:
    @gated_tool(mcp, None)
    async def list_markets() -> dict[str, Any]:
        """List the markets wcapi serves, with each one's name and location.

        Every other tool reads the `primary` market unless its `market` argument names another.
        """
        return market_list(current_databases().markets).model_dump(mode="json")
