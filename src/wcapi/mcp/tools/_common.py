"""Helpers shared by the MCP tool modules."""

import datetime as dt
import functools
import logging
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass, field
from typing import Annotated, Any, ParamSpec, TypeVar

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field
from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from wcapi.db import replica
from wcapi.db.sde import SdeType
from wcapi.mcp.auth import current_databases, current_user, require_feature

log = logging.getLogger("wcapi.mcp")

P = ParamSpec("P")
R = TypeVar("R")

MarketKey = Annotated[str, Field(description="Market to read: a `market` value from list_markets.")]

READ_ONLY = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)


def gated_tool(
    mcp: FastMCP, feature: str | None
) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[R]]]:
    """Register an async read-only tool that requires `feature` (or, with None, any valid token).

    The check runs before the tool body, so a new tool cannot forget it.
    Results are returned as JSON text only: the dicts have no useful output schema, and
    `structuredContent` would send every payload twice.
    """

    def decorator(fn: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
        @functools.wraps(fn)
        async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            if feature is None:
                current_user()
            else:
                require_feature(feature)
            return await fn(*args, **kwargs)

        mcp.tool(annotations=READ_ONLY, structured_output=False)(wrapper)
        return wrapper

    return decorator


def clamp(value: int, low: int, high: int) -> int:
    return max(low, min(value, high))


def iso(ts: dt.datetime | None) -> str | None:
    return ts.isoformat() if ts else None


def contains_ci(column: InstrumentedAttribute[Any], text: str) -> ColumnElement[bool]:
    """Case-insensitive substring match; `%` and `_` in `text` match literally."""
    return func.lower(column).contains(text.strip().lower(), autoescape=True)


async def jita_prices(
    session: AsyncSession, type_ids: Collection[int]
) -> dict[int, replica.JitaPrice]:
    if not type_ids:
        return {}
    rows = await session.scalars(
        select(replica.JitaPrice).where(replica.JitaPrice.type_id.in_(type_ids))
    )
    return {j.type_id: j for j in rows}


@dataclass
class BuildableFlags:
    """`sdetypes.is_buildable` by type ID and by lowercase item name. A type is absent when its
    flag is unknown."""

    by_id: dict[int, bool] = field(default_factory=dict)
    by_name: dict[str, bool] = field(default_factory=dict)


async def buildable_flags(type_ids: Collection[int], names: Collection[str]) -> BuildableFlags:
    """Look up every item in one query. `names` are lowercase names of items with no known type ID;
    matching them scans the table, so pass the type ID where there is one.

    Without a readable SDE replica every flag is unknown; the caller's other data is still good.
    """
    flags = BuildableFlags()
    matches: list[ColumnElement[bool]] = []
    if type_ids:
        matches.append(SdeType.type_id.in_(type_ids))
    if names:
        matches.append(func.lower(SdeType.type_name).in_(names))
    session = current_databases().sde_session() if matches else None
    if session is None:
        return flags
    try:
        async with session:
            rows = list(await session.scalars(select(SdeType).where(or_(*matches))))
    except SQLAlchemyError:
        log.exception("cannot read is_buildable from the SDE replica")
        return flags

    by_name: dict[str, set[bool | None]] = {}
    for row in rows:
        if row.is_buildable is not None:
            flags.by_id[row.type_id] = row.is_buildable
        if row.type_name is not None:
            by_name.setdefault(row.type_name.lower(), set()).add(row.is_buildable)
    for name, values in by_name.items():
        # Types that share a name but not a flag leave it unknown which one was meant.
        if len(values) == 1 and (value := values.pop()) is not None:
            flags.by_name[name] = value
    return flags


def markup_pct(local: float, jita: float) -> float | None:
    return round((local - jita) / jita * 100, 2) if local > 0 and jita > 0 else None


def match_by_name(candidates: dict[int, str], name: str, kind: str) -> int:
    """Resolve `name` to one id: a unique case-insensitive exact match, else a unique
    substring match. Raises ValueError when nothing or several things match."""
    needle = name.strip().lower()
    exact = [i for i, n in candidates.items() if n.lower() == needle]
    if len(exact) == 1:
        return exact[0]
    partial = [(i, n) for i, n in candidates.items() if needle in n.lower()]
    if not partial:
        raise ValueError(f"{kind} matching {name!r} not found")
    if len(partial) > 1:
        choices = ", ".join(f"{n} (id={i})" for i, n in partial[:10])
        raise ValueError(f"Multiple {kind.lower()}s match {name!r}: {choices}")
    return partial[0][0]
