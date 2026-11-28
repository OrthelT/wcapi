import datetime as dt
import hashlib
from typing import Any

from fastapi import Request, Response, status
from pydantic import BaseModel

CACHE_CONTROL = "private, max-age=300"
# Typed to match FastAPI's `responses` parameter (dict keys are invariant).
Responses = dict[int | str, dict[str, Any]]
NOT_MODIFIED: Responses = {304: {"description": "Not modified"}}


def utc(value: dt.datetime) -> dt.datetime:
    """Mark a naive UTC timestamp from the database as UTC."""
    return value.replace(tzinfo=dt.UTC)


def utc_or_none(value: dt.datetime | None) -> dt.datetime | None:
    return utc(value) if value is not None else None


def cached(request: Request, response: Response, body: BaseModel) -> Response | None:
    """Set ETag/Cache-Control on `response`; return a bare 304 if the client is current."""
    etag = f'"{hashlib.sha256(body.model_dump_json().encode()).hexdigest()[:32]}"'
    headers = {"ETag": etag, "Cache-Control": CACHE_CONTROL}
    if request.headers.get("If-None-Match") == etag:
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    response.headers.update(headers)
    return None
