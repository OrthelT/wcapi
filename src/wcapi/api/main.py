"""API entry point: `uv run uvicorn wcapi.api.main:app`. Reads only from the replica."""

import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from importlib.metadata import version
from pathlib import Path

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.routing import Route

from wcapi.api.access_log import SkipHealthCheckAccessLog, install_filter
from wcapi.api.deps import MARKET_NOT_READY
from wcapi.api.docs import DOCS_PATH, add_eve_sign_in_docs
from wcapi.api.routers import doctrines, freshness, hit_list, market, markets
from wcapi.config import Settings, get_settings
from wcapi.db.markets import MarketDatabases
from wcapi.markets import load_markets
from wcapi.mcp import create_mcp_app, create_mcp_server
from wcapi.sso.routes import build_sso
from wcapi.tokens import FEATURES

log = logging.getLogger("wcapi.api")


def check_database_exists(engine: AsyncEngine) -> None:
    """Refuse to start on a missing SQLite file instead of letting the first query create an
    empty one: an empty file at the replica path would get in the way of the sync process's
    first download."""
    path = engine.url.database
    if engine.dialect.name == "sqlite" and path and path != ":memory:" and not Path(path).exists():
        raise RuntimeError(f"database file {path} does not exist; start wcapi-sync first")


def create_app(
    settings: Settings | None = None,
    *,
    eve_transport: httpx.AsyncBaseTransport | None = None,
    clock: Callable[[], float] = time.time,
) -> FastAPI:
    """`eve_transport` and `clock` exist for tests: a fake EVE and a clock they can move."""
    settings = settings or get_settings()
    settings.check_sso()
    served_markets = load_markets(settings.markets_file)
    mcp = create_mcp_server(served_markets)
    # Everyone who signs in with EVE gets every feature; api_tokens can be narrower.
    sso = (
        build_sso(
            settings,
            features=frozenset(FEATURES),
            user_agent=f"wcapi/{version('wcapi')}",
            eve_transport=eve_transport,
            clock=clock,
        )
        if settings.sso_enabled
        else None
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        databases = MarketDatabases(settings, served_markets)
        check_database_exists(databases.primary_engine)
        app.state.databases = databases
        if sso is not None:
            log.info(
                "EVE SSO sign-in is on for %d alliances; callback %s/callback",
                len(sso.alliances),
                settings.public_url,
            )
        elif not settings.api_tokens:
            log.warning("WCAPI_API_TOKENS is empty: every request will get 401")
        try:
            async with mcp.session_manager.run():
                yield
        finally:
            if sso is not None:
                await sso.eve.aclose()
            await databases.dispose()

    app = FastAPI(
        title="wcapi",
        version="0.1.0",
        description=(
            "Winter Coalition market and doctrine data, served from local replicas of the "
            "market databases."
        ),
        lifespan=lifespan,
        # With sign-in on, `add_eve_sign_in_docs` below serves the docs page instead.
        docs_url=DOCS_PATH if sso is None else None,
    )
    # Bearer tokens travel in a header, not cookies, so credentials stay off.
    # "Authorization" must be listed explicitly: browsers don't match it against "*".
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_allow_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=[
            "Authorization",
            "If-None-Match",
            "Content-Type",
            "Accept",
            "Mcp-Session-Id",
            "Mcp-Protocol-Version",
            "Last-Event-ID",
        ],
        expose_headers=["ETag", "Mcp-Session-Id"],
        max_age=600,
    )
    app.add_middleware(SkipHealthCheckAccessLog)
    install_filter()
    app.state.api_tokens = settings.api_tokens
    app.state.sso = sso
    if sso is not None:
        assert settings.public_url is not None  # sso_enabled requires it
        app.router.routes.extend(sso.routes)
        add_eve_sign_in_docs(app, settings.public_url)
    app.include_router(markets.router, prefix="/api")
    for router in (freshness.router, market.router, doctrines.router, hit_list.router):
        app.include_router(router, prefix="/api", responses=MARKET_NOT_READY)
    app.router.routes.append(
        Route("/mcp", endpoint=create_mcp_app(mcp, app), methods=["GET", "POST", "DELETE"])
    )
    return app


app = create_app()
