import asyncio
import datetime as dt
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from wcapi.api.main import create_app
from wcapi.config import Settings
from wcapi.db import models
from wcapi.db.session import init_db, make_engine, make_sessionmaker

ALICE = {"Authorization": "Bearer token-alice"}
BOB = {"Authorization": "Bearer token-bob"}
NOW = dt.datetime(2026, 9, 29, 12, 0, 0)


async def _seed(url: str) -> None:
    engine = make_engine(url)
    await init_db(engine)
    async with make_sessionmaker(engine)() as s:
        s.add_all(
            [
                models.Region(region_id=10000002, name="The Forge", fetched_at=NOW),
                models.Region(region_id=10000043, name="Domain", fetched_at=NOW),
                models.Region(region_id=10000001, name=None, fetched_at=NOW),
                models.MarketHistory(
                    region_id=10000002,
                    type_id=34,
                    date=dt.date(2026, 9, 28),
                    average=4.0,
                    highest=4.1,
                    lowest=3.9,
                    order_count=10,
                    volume=1000,
                    fetched_at=NOW,
                ),
            ]
        )
        await s.commit()
    await engine.dispose()


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    url = f"sqlite+aioturso:///{tmp_path / 'test.db'}"
    asyncio.run(_seed(url))
    with TestClient(create_app(Settings(database_url=url))) as c:
        yield c


def test_requires_token(client: TestClient):
    assert client.get("/api/markets/regions").status_code == 401
    r = client.get("/api/markets/regions", headers={"Authorization": "Bearer nope"})
    assert r.status_code == 401


def test_requires_markets_feature(client: TestClient):
    assert client.get("/api/markets/regions", headers=BOB).status_code == 403


def test_list_regions_skips_unnamed_and_sets_cache_headers(client: TestClient):
    r = client.get("/api/markets/regions", headers=ALICE)
    assert r.status_code == 200
    body = r.json()
    assert [(x["region_id"], x["name"]) for x in body["regions"]] == [
        (10000002, "The Forge"),
        (10000043, "Domain"),
    ]
    assert body["fetched_at"].startswith("2026-09-29T12:00:00")
    assert r.headers["ETag"]
    assert "max-age" in r.headers["Cache-Control"]


def test_conditional_get_returns_304(client: TestClient):
    etag = client.get("/api/markets/regions", headers=ALICE).headers["ETag"]
    r = client.get("/api/markets/regions", headers={**ALICE, "If-None-Match": etag})
    assert r.status_code == 304
    assert r.headers["ETag"] == etag


def test_history(client: TestClient):
    r = client.get("/api/markets/regions/10000002/history", params={"type_id": 34}, headers=ALICE)
    assert r.status_code == 200
    body = r.json()
    assert body["region_id"] == 10000002
    assert body["history"] == [
        {
            "date": "2026-09-28",
            "average": 4.0,
            "highest": 4.1,
            "lowest": 3.9,
            "order_count": 10,
            "volume": 1000,
        }
    ]


def test_history_missing_is_404_and_type_id_required(client: TestClient):
    url = "/api/markets/regions/10000002/history"
    assert client.get(url, params={"type_id": 999}, headers=ALICE).status_code == 404
    assert client.get(url, headers=ALICE).status_code == 422


def test_cors_preflight_allows_bearer_from_any_origin(client: TestClient):
    r = client.options(
        "/api/markets/regions",
        headers={
            "Origin": "https://app.example",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization",
        },
    )
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == "*"
    assert "authorization" in r.headers["access-control-allow-headers"].lower()
    assert "access-control-allow-credentials" not in r.headers


def test_cors_exposes_etag(client: TestClient):
    r = client.get("/api/markets/regions", headers={**ALICE, "Origin": "https://app.example"})
    assert r.headers["access-control-allow-origin"] == "*"
    assert "etag" in r.headers["access-control-expose-headers"].lower()


def test_cors_explicit_origins_reject_others(tmp_path: Path):
    settings = Settings(
        database_url=f"sqlite+aioturso:///{tmp_path / 'c.db'}",
        cors_allow_origins=["https://allowed.example"],
    )
    preflight = {"Access-Control-Request-Method": "GET"}
    with TestClient(create_app(settings)) as c:
        ok = c.options(
            "/api/markets/regions", headers={**preflight, "Origin": "https://allowed.example"}
        )
        bad = c.options(
            "/api/markets/regions", headers={**preflight, "Origin": "https://evil.example"}
        )
    assert ok.headers["access-control-allow-origin"] == "https://allowed.example"
    assert bad.status_code == 400
