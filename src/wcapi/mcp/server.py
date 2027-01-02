"""Stateless Streamable HTTP MCP server mounted inside wcapi."""

from fastapi import FastAPI
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.server import StreamableHTTPASGIApp
from mcp.server.transport_security import TransportSecuritySettings
from starlette.types import ASGIApp

from wcapi.markets import PRIMARY, Market
from wcapi.mcp.auth import McpBearerAuthApp
from wcapi.mcp.tools import doctrines, freshness, hit_list, market, markets


def create_mcp_server(served_markets: dict[str, Market]) -> FastMCP:
    """Build a fresh FastMCP server with all wcapi read-only tools registered."""
    market_names = "; ".join(f"{key} = {m.name}" for key, m in served_markets.items())
    mcp = FastMCP(
        name="wcapi",
        instructions=(
            "Read-only Winter Coalition EVE Online market and doctrine readiness data. "
            f"Every tool reads one market, chosen with `market`: {market_names}. The default is "
            f"{PRIMARY}; when the user names another market or its system, pass that market. "
            "Use list_markets for market locations; get_freshness for data timestamps; "
            "search_market_items, get_market_item, "
            "get_order_book, get_market_history, get_watchlist, get_low_stock_items, "
            "get_market_movers and price_items for market queries; and list_doctrines, "
            "get_doctrine, get_fit, get_doctrine_gaps, get_doctrine_item_demand, "
            "get_item_doctrine_usage and get_fit_cost for doctrine readiness and logistics. "
            "Use get_hit_list for what to build or buy to restock doctrine items: it is the "
            "Hit List page of the Winter Coalition market app."
        ),
        stateless_http=True,
        json_response=True,
        # Requests arrive behind Caddy (Host: api.wintercomarkets.space) and are authenticated
        # via bearer tokens, so localhost-only DNS rebinding protection must be disabled.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    markets.register(mcp)
    freshness.register(mcp)
    market.register(mcp)
    doctrines.register(mcp)
    hit_list.register(mcp)
    # Initialize the StreamableHTTPSessionManager so `mcp.session_manager` is ready for lifespan.
    mcp.streamable_http_app()
    return mcp


def create_mcp_app(mcp: FastMCP, app: FastAPI) -> ASGIApp:
    """Wrap `mcp`'s Streamable HTTP ASGI handler with wcapi bearer-token auth."""
    return McpBearerAuthApp(StreamableHTTPASGIApp(mcp.session_manager), app)
