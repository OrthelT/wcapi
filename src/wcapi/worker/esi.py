"""Minimal ESI client: pinned headers, conditional requests, rate-limit awareness."""

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from wcapi.config import Settings

log = logging.getLogger(__name__)


class CircuitOpenError(Exception):
    """Too many 4xx responses; the job must stop calling ESI for a while."""


class CircuitBreaker:
    """Per-job breaker: trips when 4xx responses in a sliding window exceed a limit.

    ESI's legacy error limit is 100 non-2xx/3xx per minute, after which *every*
    route returns 420. We trip far below that.
    """

    def __init__(self, max_errors: int, window_seconds: float, cooldown_seconds: float) -> None:
        self.max_errors = max_errors
        self.window = window_seconds
        self.cooldown = cooldown_seconds
        self._errors: deque[float] = deque()
        self._open_until = 0.0

    def check(self) -> None:
        if time.monotonic() < self._open_until:
            raise CircuitOpenError(f"circuit open for {self._open_until - time.monotonic():.0f}s")

    def record_error(self) -> None:
        now = time.monotonic()
        self._errors.append(now)
        while self._errors and now - self._errors[0] > self.window:
            self._errors.popleft()
        if len(self._errors) >= self.max_errors:
            self._open_until = now + self.cooldown
            self._errors.clear()
            log.error("circuit breaker tripped; cooling down %.0fs", self.cooldown)


@dataclass
class EsiResponse:
    status: int
    data: Any  # parsed JSON on 200, None on 304
    etag: str | None
    last_modified: str | None
    expires: datetime | None  # naive UTC


def parse_http_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return parsedate_to_datetime(value).astimezone(UTC).replace(tzinfo=None)
    except (TypeError, ValueError):
        return None


class EsiClient:
    def __init__(
        self,
        settings: Settings,
        breaker: CircuitBreaker,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._breaker = breaker
        self._client = client or httpx.AsyncClient(
            base_url=settings.esi_base_url,
            timeout=30,
            headers={
                "X-Compatibility-Date": settings.esi_compatibility_date,
                "User-Agent": settings.esi_user_agent,
                "Accept": "application/json",
            },
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
    ) -> EsiResponse:
        """GET with conditional headers. Returns status 200 (data) or 304 (no data)."""
        headers: dict[str, str] = {}
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified

        self._breaker.check()
        resp = await self._client.get(path, params=params, headers=headers)
        if resp.status_code == 429:
            delay = float(resp.headers.get("Retry-After", "10"))
            log.warning("429 on %s; sleeping %.0fs then retrying once", path, delay)
            await asyncio.sleep(delay)
            self._breaker.check()
            resp = await self._client.get(path, params=params, headers=headers)

        if resp.status_code == 420 or (400 <= resp.status_code < 500):
            self._breaker.record_error()
        if resp.status_code not in (200, 304):
            raise httpx.HTTPStatusError(
                f"ESI {resp.status_code} for {path}", request=resp.request, response=resp
            )

        await self._throttle(resp)
        return EsiResponse(
            status=resp.status_code,
            data=resp.json() if resp.status_code == 200 else None,
            etag=resp.headers.get("ETag"),
            last_modified=resp.headers.get("Last-Modified"),
            expires=parse_http_date(resp.headers.get("Expires")),
        )

    async def _throttle(self, resp: httpx.Response) -> None:
        """Slow down as the rate-limit bucket or legacy error budget runs low."""
        h = resp.headers
        s = self._settings
        remaining = h.get("X-Ratelimit-Remaining")
        if remaining is not None and int(remaining) <= s.ratelimit_low_watermark:
            log.info(
                "rate-limit bucket %s low (%s left); backing off",
                h.get("X-Ratelimit-Group"),
                remaining,
            )
            await asyncio.sleep(5)
        legacy = h.get("X-Esi-Error-Limit-Remain")
        if legacy is not None and int(legacy) <= s.error_limit_low_watermark:
            reset = float(h.get("X-Esi-Error-Limit-Reset", "60"))
            log.warning("legacy error budget low (%s); sleeping %.0fs", legacy, reset)
            await asyncio.sleep(reset)


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)
