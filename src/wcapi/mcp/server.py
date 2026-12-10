"""Stateless Streamable HTTP MCP server mounted inside wcapi."""

from fastapi import FastAPI
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.server import StreamableHTTPASGIApp
from mcp.server.transport_security import TransportSecuritySettings
from starlette.types import ASGIApp

from wcapi.mcp.auth import McpBearerAuthApp
from wcapi.mcp.tools import doctrines, freshness, market


def create_mcp_server() -> FastMCP:
    """Build a fresh FastMCP server with all wcapi read-only tools registered."""
    mcp = FastMCP(
        name="wcapi",
        instructions=(
            "Read-only Winter Coalition EVE Online market and doctrine readiness data. "
            "Use get_freshness for data timestamps; search_market_items, get_market_item, "
            "get_order_book, get_market_history, get_watchlist, get_low_stock_items, "
            "get_market_movers and price_items for market queries; and list_doctrines, "
            "get_doctrine, get_fit, get_doctrine_gaps, get_doctrine_item_demand, "
            "get_item_doctrine_usage and get_fit_cost for doctrine readiness and logistics."
        ),
        stateless_http=True,
        json_response=True,
        # Requests arrive behind Caddy (Host: api.wintercomarkets.space) and are authenticated
        # via bearer tokens, so localhost-only DNS rebinding protection must be disabled.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    freshness.register(mcp)
    market.register(mcp)
    doctrines.register(mcp)
    # Initialize the StreamableHTTPSessionManager so `mcp.session_manager` is ready for lifespan.
    mcp.streamable_http_app()
    return mcp


def create_mcp_app(mcp: FastMCP, app: FastAPI) -> ASGIApp:
    """Wrap `mcp`'s Streamable HTTP ASGI handler with wcapi bearer-token auth."""
    return McpBearerAuthApp(StreamableHTTPASGIApp(mcp.session_manager), app)
