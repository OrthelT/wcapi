"""API entry point: `uv run uvicorn wcapi.api.main:app`. Reads only from the replica."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.routing import Route

from wcapi.api.routers import doctrines, freshness, market
from wcapi.config import Settings, get_settings
from wcapi.db.session import make_engine, make_sessionmaker
from wcapi.mcp import create_mcp_app, create_mcp_server

log = logging.getLogger("wcapi.api")


def check_database_exists(engine: AsyncEngine) -> None:
    """Refuse to start on a missing SQLite file instead of letting the first query create an
    empty one: an empty file at the replica path would get in the way of the sync process's
    first download."""
    path = engine.url.database
    if engine.dialect.name == "sqlite" and path and path != ":memory:" and not Path(path).exists():
        raise RuntimeError(f"database file {path} does not exist; start wcapi-sync first")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    mcp = create_mcp_server()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = make_engine(settings.database_url)
        check_database_exists(engine)
        app.state.sessionmaker = make_sessionmaker(engine)
        if not settings.api_tokens:
            log.warning("WCAPI_API_TOKENS is empty: every request will get 401")
        try:
            async with mcp.session_manager.run():
                yield
        finally:
            await engine.dispose()

    app = FastAPI(
        title="wcapi",
        version="0.1.0",
        description=(
            "Winter Coalition market and doctrine data, served from a local replica of the "
            "market database."
        ),
        lifespan=lifespan,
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
    app.state.api_tokens = settings.api_tokens
    app.include_router(freshness.router, prefix="/api")
    app.include_router(market.router, prefix="/api")
    app.include_router(doctrines.router, prefix="/api")
    app.router.routes.append(
        Route("/mcp", endpoint=create_mcp_app(mcp, app), methods=["GET", "POST", "DELETE"])
    )
    return app


app = create_app()
