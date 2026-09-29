"""API entry point: `uv run uvicorn wcapi.api.main:app`. Reads only from the database."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from wcapi.api.routers import markets
from wcapi.config import get_settings
from wcapi.db.session import make_engine, make_sessionmaker


def create_app(database_url: str | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = make_engine(database_url or get_settings().database_url)
        app.state.sessionmaker = make_sessionmaker(engine)
        yield
        await engine.dispose()

    app = FastAPI(
        title="wcapi",
        version="0.1.0",
        description="Cached EVE Online ESI data. Never proxies ESI live.",
        lifespan=lifespan,
    )
    app.include_router(markets.router, prefix="/api")
    return app


app = create_app()
