"""Keep the admin tool's health check requests out of the uvicorn access log.

The admin tool's home screen requests /api/freshness every few seconds, which filled the API log
with 401 lines. It marks those requests with HEALTH_CHECK_USER_AGENT. The middleware sets a
context variable for a marked request from loopback, and the filter drops the access log line.
This works because uvicorn writes the access log line inside the ASGI `send` call, which runs in
the request's context.

Requests through Caddy are not from loopback: uvicorn replaces the client address with the one in
X-Forwarded-For. So a client outside the server cannot hide its requests by copying the
User-Agent.

This module uses only the standard library, so the admin tool can import the constant.
"""

import logging
from collections.abc import Awaitable, Callable, MutableMapping
from contextvars import ContextVar
from typing import Any

HEALTH_CHECK_USER_AGENT = "wcapi-admin health check"

Scope = MutableMapping[str, Any]
ASGIApp = Callable[[Scope, Any, Any], Awaitable[None]]

_LOOPBACK = frozenset({"127.0.0.1", "::1"})
_skip_access_log: ContextVar[bool] = ContextVar("skip_access_log", default=False)


class SkipHealthCheckAccessLog:
    """ASGI middleware that marks the admin tool's health check requests."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Any, send: Any) -> None:
        if scope["type"] == "http" and _is_health_check(scope):
            token = _skip_access_log.set(True)
            try:
                await self.app(scope, receive, send)
            finally:
                _skip_access_log.reset(token)
        else:
            await self.app(scope, receive, send)


def _is_health_check(scope: Scope) -> bool:
    client = scope.get("client")
    if not client or client[0] not in _LOOPBACK:
        return False
    agent = HEALTH_CHECK_USER_AGENT.encode()
    return any(name == b"user-agent" and value == agent for name, value in scope["headers"])


class HealthCheckFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not _skip_access_log.get()


_filter = HealthCheckFilter()


def install_filter() -> None:
    """Add the filter to the uvicorn access logger. Safe to call more than once: Logger.addFilter
    ignores a filter it already has. Call it after uvicorn configures logging, which it does
    before it imports the app."""
    logging.getLogger("uvicorn.access").addFilter(_filter)
