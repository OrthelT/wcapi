"""Bearer-token authentication and request context for the MCP endpoint.

Accepts the same tokens (`resolve_user`) and feature names (`MARKETS`, `DOCTRINES`) as the REST
API in `wcapi.api.auth`.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from wcapi.api.auth import resolve_user
from wcapi.config import ApiUser
from wcapi.db.markets import MarketDatabases

_current_user: ContextVar[ApiUser | None] = ContextVar("wcapi_mcp_user", default=None)
_current_databases: ContextVar[MarketDatabases | None] = ContextVar(
    "wcapi_mcp_databases", default=None
)


def current_user() -> ApiUser:
    """Return the authenticated user for the current MCP request."""
    user = _current_user.get()
    if user is None:
        raise RuntimeError("MCP request has no authenticated user")
    return user


def require_feature(feature: str) -> ApiUser:
    """Ensure the authenticated MCP caller holds `feature`, else raise PermissionError."""
    user = current_user()
    if feature not in user.features:
        raise PermissionError(f"Feature {feature} required")
    return user


def current_databases() -> MarketDatabases:
    databases = _current_databases.get()
    if databases is None:
        raise RuntimeError("MCP request has no market databases")
    return databases


@asynccontextmanager
async def open_session(market: str) -> AsyncIterator[AsyncSession]:
    """Open a read-only SQLAlchemy AsyncSession on `market`'s replica."""
    async with current_databases().session(market) as session:
        yield session


def _extract_bearer_token(scope: Scope) -> str | None:
    for raw_name, raw_value in scope.get("headers", ()):
        if raw_name.lower() == b"authorization":
            value = raw_value.decode("latin-1")
            scheme, _, token = value.partition(" ")
            if scheme.lower() == "bearer" and token.strip():
                return token.strip()
            return None
    return None


class McpBearerAuthApp:
    """ASGI wrapper that enforces bearer-token auth and binds request context for MCP tools."""

    def __init__(self, inner: ASGIApp, app: FastAPI) -> None:
        self._inner = inner
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._inner(scope, receive, send)
            return

        token = _extract_bearer_token(scope)
        user = resolve_user(self._app, token) if token is not None else None
        if user is None:
            challenge = "Bearer"
            sso = self._app.state.sso
            if sso is not None:
                # An MCP client reads this address to find where to sign in (RFC 9728).
                challenge = f'Bearer resource_metadata="{sso.resource_metadata_url}"'
            response = JSONResponse(
                {"detail": "Invalid token"},
                status_code=401,
                headers={"WWW-Authenticate": challenge},
            )
            await response(scope, receive, send)
            return

        user_tok = _current_user.set(user)
        db_tok = _current_databases.set(self._app.state.databases)
        try:
            await self._inner(scope, receive, send)
        finally:
            _current_databases.reset(db_tok)
            _current_user.reset(user_tok)
