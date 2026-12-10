"""Doctrine and fit readiness, matching wcmkts_new's rules:

* A fit's market stock is the fits_on_mkt of its scarcest item, truncated to whole fits.
* The target comes from ship_targets only. A fit without a row has no target and no
  readiness; it is never defaulted.
* A fit's name comes from ship_targets and its ship from its items, falling back to
  doctrine_fits. Some upstream doctrine_fits rows name a different fit than their fit_id.
"""

from collections import Counter, defaultdict
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from wcapi.api import schemas
from wcapi.api.auth import require_feature
from wcapi.api.caching import NOT_MODIFIED, Responses, cached
from wcapi.api.deps import Session
from wcapi.api.freshness import updated_at
from wcapi.db import replica

router = APIRouter(tags=["doctrines"], dependencies=[Depends(require_feature("DOCTRINES"))])

NOT_FOUND: Responses = {404: {"description": "Not found"}}


def readiness_pct(fits_on_mkt: int | None, target: int | None) -> int | None:
    if fits_on_mkt is None or target is None or target <= 0:
        return None
    return min(round(fits_on_mkt / target * 100), 100)


def doctrine_name(names: list[str]) -> str:
    """Upstream rows for one doctrine can disagree on its name; use the most common one
    (the first seen on a tie)."""
    return Counter(names).most_common(1)[0][0]


@dataclass
class _FitFacts:
    ship_type_id: int | None = None
    ship_name: str | None = None
    fits_on_mkt: int | None = None
    fit_name: str | None = None
    target: int | None = None


async def _fit_facts(session: AsyncSession, fit_ids: Collection[int]) -> dict[int, _FitFacts]:
    items = replica.DoctrineItem
    facts: dict[int, _FitFacts] = defaultdict(_FitFacts)
    stock = await session.execute(
        select(items.fit_id, func.min(items.ship_id), func.min(items.ship_name))
        .add_columns(func.min(items.fits_on_mkt))
        .where(items.fit_id.in_(fit_ids))
        .group_by(items.fit_id)
    )
    for fit_id, ship_id, ship_name, fits_on_mkt in stock:
        f = facts[fit_id]
        f.ship_type_id, f.ship_name = ship_id, ship_name
        f.fits_on_mkt = int(fits_on_mkt) if fits_on_mkt is not None else None
    targets = await session.scalars(
        select(replica.ShipTarget).where(replica.ShipTarget.fit_id.in_(fit_ids))
    )
    for t in targets:
        facts[t.fit_id].fit_name = t.fit_name
        facts[t.fit_id].target = t.ship_target
    return facts


def _fit_status(member: replica.DoctrineFit, facts: _FitFacts) -> dict[str, Any]:
    fits_on_mkt = facts.fits_on_mkt
    return {
        "fit_id": member.fit_id,
        "fit_name": facts.fit_name or member.fit_name,
        "ship_type_id": facts.ship_type_id or member.ship_type_id,
        "ship_name": facts.ship_name or member.ship_name,
        "target": facts.target,
        "fits_on_mkt": fits_on_mkt,
        "readiness_pct": readiness_pct(fits_on_mkt, facts.target),
    }


async def _items(
    session: AsyncSession, fit_ids: Collection[int]
) -> dict[int, list[schemas.FitItem]]:
    rows = await session.scalars(
        select(replica.DoctrineItem)
        .where(replica.DoctrineItem.fit_id.in_(fit_ids))
        .order_by(replica.DoctrineItem.id)
    )
    items: dict[int, list[schemas.FitItem]] = defaultdict(list)
    for r in rows:
        items[r.fit_id].append(
            schemas.FitItem(
                type_id=r.type_id,
                type_name=r.type_name,
                fit_qty=r.fit_qty,
                fits_on_mkt=int(r.fits_on_mkt),
                total_stock=r.total_stock,
                price=r.price,
                avg_vol=r.avg_vol,
                days=r.days,
                group_name=r.group_name,
                category_name=r.category_name,
            )
        )
    return items


async def _memberships(
    session: AsyncSession, doctrine_id: int | None = None, fit_id: int | None = None
) -> list[replica.DoctrineFit]:
    df = replica.DoctrineFit
    q = select(df).order_by(df.doctrine_id, df.fit_id, df.id)
    if doctrine_id is not None:
        q = q.where(df.doctrine_id == doctrine_id)
    if fit_id is not None:
        q = q.where(df.fit_id == fit_id)
    return list(await session.scalars(q))


def _by_doctrine(
    members: list[replica.DoctrineFit],
) -> dict[int, tuple[str, list[replica.DoctrineFit]]]:
    """Group rows by doctrine, one row per fit (the first, if upstream repeats a fit)."""
    grouped: dict[int, list[replica.DoctrineFit]] = defaultdict(list)
    for m in members:
        if all(m.fit_id != seen.fit_id for seen in grouped[m.doctrine_id]):
            grouped[m.doctrine_id].append(m)
    names: dict[int, list[str]] = defaultdict(list)
    for m in members:
        names[m.doctrine_id].append(m.doctrine_name)
    return {d: (doctrine_name(names[d]), fits) for d, fits in grouped.items()}


async def _doctrine_names(session: AsyncSession, doctrine_ids: Collection[int]) -> dict[int, str]:
    """Canonical name per doctrine across all of its rows (matching _by_doctrine)."""
    df = replica.DoctrineFit
    rows = await session.execute(
        select(df.doctrine_id, df.doctrine_name)
        .where(df.doctrine_id.in_(doctrine_ids))
        .order_by(df.doctrine_id, df.fit_id, df.id)
    )
    names: dict[int, list[str]] = defaultdict(list)
    for doctrine_id, name in rows:
        names[doctrine_id].append(name)
    return {d: doctrine_name(vals) for d, vals in names.items()}


async def _lead_ships(session: AsyncSession, doctrine_ids: Collection[int]) -> dict[int, int]:
    rows = await session.scalars(
        select(replica.LeadShip)
        .where(replica.LeadShip.doctrine_id.in_(doctrine_ids))
        .order_by(replica.LeadShip.id)
    )
    leads: dict[int, int] = {}
    for r in rows:
        leads.setdefault(r.doctrine_id, r.lead_ship)
    return leads


def _membership_fields(member: replica.DoctrineFit) -> dict[str, Any]:
    return {"market_flag": member.market_flag, "friendly_name": member.friendly_name}


@router.get("/doctrines", response_model=schemas.DoctrineList, responses=NOT_MODIFIED)
async def list_doctrines(request: Request, response: Response, session: Session):
    """Every doctrine with the market readiness of each of its fits."""
    members = await _memberships(session)
    doctrines = _by_doctrine(members)
    facts = await _fit_facts(session, {m.fit_id for m in members})
    leads = await _lead_ships(session, doctrines)
    body = schemas.DoctrineList(
        updated_at=await updated_at(session, "doctrines"),
        doctrines=[
            schemas.Doctrine(
                doctrine_id=doctrine_id,
                name=name,
                lead_ship_type_id=leads.get(doctrine_id),
                fits=[
                    schemas.DoctrineFit(**_fit_status(m, facts[m.fit_id]), **_membership_fields(m))
                    for m in fits
                ],
            )
            for doctrine_id, (name, fits) in doctrines.items()
        ],
    )
    return cached(request, response, body) or body


@router.get(
    "/doctrines/{doctrine_id}",
    response_model=schemas.DoctrineDetail,
    responses={**NOT_MODIFIED, **NOT_FOUND},
)
async def get_doctrine(doctrine_id: int, request: Request, response: Response, session: Session):
    """One doctrine with each fit's readiness and item stock."""
    members = await _memberships(session, doctrine_id=doctrine_id)
    if not members:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Doctrine not found")
    name, fits = _by_doctrine(members)[doctrine_id]
    fit_ids = {m.fit_id for m in fits}
    facts = await _fit_facts(session, fit_ids)
    items = await _items(session, fit_ids)
    leads = await _lead_ships(session, [doctrine_id])
    body = schemas.DoctrineDetail(
        updated_at=await updated_at(session, "doctrines"),
        doctrine_id=doctrine_id,
        name=name,
        lead_ship_type_id=leads.get(doctrine_id),
        fits=[
            schemas.DoctrineFitDetail(
                **_fit_status(m, facts[m.fit_id]),
                **_membership_fields(m),
                items=items[m.fit_id],
            )
            for m in fits
        ],
    )
    return cached(request, response, body) or body


@router.get(
    "/fits/{fit_id}", response_model=schemas.FitDetail, responses={**NOT_MODIFIED, **NOT_FOUND}
)
async def get_fit(fit_id: int, request: Request, response: Response, session: Session):
    """One fit with its readiness, item stock and the doctrines that use it."""
    members = await _memberships(session, fit_id=fit_id)
    if not members:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Fit not found")
    by_doctrine = _by_doctrine(members)
    names = await _doctrine_names(session, by_doctrine)
    facts = await _fit_facts(session, [fit_id])
    items = await _items(session, [fit_id])
    body = schemas.FitDetail(
        **_fit_status(members[0], facts[fit_id]),
        updated_at=await updated_at(session, "doctrines"),
        doctrines=[
            schemas.FitDoctrine(
                doctrine_id=doctrine_id,
                doctrine_name=names.get(doctrine_id, name),
                **_membership_fields(fits[0]),
            )
            for doctrine_id, (name, fits) in by_doctrine.items()
        ],
        items=items[fit_id],
    )
    return cached(request, response, body) or body
