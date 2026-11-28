from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import ALICE
from wcapi.api.main import create_app
from wcapi.config import Settings

STATS = "/api/market/stats"


def test_database_url_defaults_to_replica_path():
    settings = Settings(replica_path="/opt/esi-api/data/wcmktnewkeep.db", database_url="")
    assert settings.database_url == "sqlite+aioturso:////opt/esi-api/data/wcmktnewkeep.db"
    explicit = Settings(replica_path="a.db", database_url="sqlite+aioturso:///b.db")
    assert explicit.database_url == "sqlite+aioturso:///b.db"


def test_refuses_to_start_without_replica_file(tmp_path: Path):
    missing = tmp_path / "missing.db"
    with pytest.raises(RuntimeError, match="start wcapi-sync first"):
        with TestClient(create_app(Settings(database_url=f"sqlite+aioturso:///{missing}"))):
            pass
    assert not missing.exists()


def test_cors_preflight_allows_bearer_from_any_origin(replica_client: TestClient):
    r = replica_client.options(
        STATS,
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


def test_cors_exposes_etag(replica_client: TestClient):
    r = replica_client.get(STATS, headers={**ALICE, "Origin": "https://app.example"})
    assert r.headers["access-control-allow-origin"] == "*"
    assert "etag" in r.headers["access-control-expose-headers"].lower()


def test_cors_explicit_origins_reject_others(replica_url: str):
    settings = Settings(database_url=replica_url, cors_allow_origins=["https://allowed.example"])
    preflight = {"Access-Control-Request-Method": "GET"}
    with TestClient(create_app(settings)) as c:
        ok = c.options(STATS, headers={**preflight, "Origin": "https://allowed.example"})
        bad = c.options(STATS, headers={**preflight, "Origin": "https://evil.example"})
    assert ok.headers["access-control-allow-origin"] == "https://allowed.example"
    assert bad.status_code == 400
