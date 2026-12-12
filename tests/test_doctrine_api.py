from pathlib import Path

import pytest
import turso
from fastapi.testclient import TestClient

from conftest import ALICE, API_TOKENS, BOB, build_replica
from wcapi.api.main import create_app
from wcapi.api.routers.doctrines import doctrine_name, readiness_pct
from wcapi.config import Settings

# Fit 39: items have fits_on_mkt 15 and 7.5 -> 7 complete fits (truncated, as wcmkts_new does);
# ship_targets target 20 -> round(7 / 20 * 100) = 35%.
FIT_39 = {
    "fit_id": 39,
    "fit_name": "WC Hurricane",
    "ship_type_id": 24702,
    "ship_name": "Hurricane",
    "target": 20,
    "fits_on_mkt": 7,
    "readiness_pct": 35,
}
# Fit 40 has no ship_targets row: target and readiness are unknown, never defaulted.
FIT_40 = {
    "fit_id": 40,
    "fit_name": "WC Hurricane Alt",
    "ship_type_id": 24702,
    "ship_name": "Hurricane",
    "target": None,
    "fits_on_mkt": 15,
    "readiness_pct": None,
}


@pytest.mark.parametrize("path", ["/api/doctrines", "/api/doctrines/21", "/api/fits/39"])
def test_doctrine_routes_require_doctrines_feature(replica_client: TestClient, path: str):
    assert replica_client.get(path).status_code == 401
    assert replica_client.get(path, headers=BOB).status_code == 403
    assert replica_client.get(path, headers=ALICE).status_code == 200


def test_list_doctrines_with_fit_readiness(replica_client: TestClient):
    r = replica_client.get("/api/doctrines", headers=ALICE)
    body = r.json()
    assert body["updated_at"] == "2026-11-25T07:26:41.701424Z"
    assert body["doctrines"] == [
        {
            "doctrine_id": 21,
            "name": "Hurricane Fleet",
            "lead_ship_type_id": 24702,
            "fits": [
                {**FIT_39, "market_flag": "primary", "friendly_name": "Hurricane"},
                {**FIT_40, "market_flag": "both", "friendly_name": None},
            ],
        },
        {
            "doctrine_id": 30,
            "name": "冬季飓风",
            "lead_ship_type_id": 24702,
            # The doctrine_fits row says 'Raven'; the fit's items and ship_targets win.
            "fits": [{**FIT_39, "market_flag": "deployment", "friendly_name": "Hurricane"}],
        },
    ]
    assert r.headers["ETag"]


def test_doctrines_etag_returns_304(replica_client: TestClient):
    etag = replica_client.get("/api/doctrines", headers=ALICE).headers["ETag"]
    r = replica_client.get("/api/doctrines", headers={**ALICE, "If-None-Match": etag})
    assert r.status_code == 304


def test_doctrine_detail_includes_items(replica_client: TestClient):
    body = replica_client.get("/api/doctrines/21", headers=ALICE).json()
    assert body["updated_at"] == "2026-11-25T07:26:41.701424Z"
    assert body["name"] == "Hurricane Fleet"
    fit = body["fits"][0]
    assert {k: fit[k] for k in FIT_39} == FIT_39
    assert fit["items"] == [
        {
            "type_id": 24702,
            "type_name": "Hurricane",
            "fit_qty": 1,
            "fits_on_mkt": 15,
            "total_stock": 15,
            "price": 61000000.0,
            "avg_vol": 2.0,
            "days": 6.0,
            "group_name": "Combat Battlecruiser",
            "category_name": "Ship",
        },
        {
            "type_id": 2048,
            "type_name": "Damage Control II",
            "fit_qty": 1,
            "fits_on_mkt": 7,
            "total_stock": 300,
            "price": 1198900.0,
            "avg_vol": 25.0,
            "days": 12.0,
            "group_name": "Damage Control",
            "category_name": "Module",
        },
    ]
    assert [f["fit_id"] for f in body["fits"]] == [39, 40]


def test_unknown_doctrine_and_fit_are_404(replica_client: TestClient):
    assert replica_client.get("/api/doctrines/999", headers=ALICE).status_code == 404
    assert replica_client.get("/api/fits/999", headers=ALICE).status_code == 404


def test_fit_detail_lists_doctrines(replica_client: TestClient):
    body = replica_client.get("/api/fits/39", headers=ALICE).json()
    assert body["updated_at"] == "2026-11-25T07:26:41.701424Z"
    assert {k: body[k] for k in FIT_39} == FIT_39
    assert body["doctrines"] == [
        {
            "doctrine_id": 21,
            "doctrine_name": "Hurricane Fleet",
            "market_flag": "primary",
            "friendly_name": "Hurricane",
        },
        {
            "doctrine_id": 30,
            "doctrine_name": "冬季飓风",
            "market_flag": "deployment",
            "friendly_name": "Hurricane",
        },
    ]
    assert [i["type_id"] for i in body["items"]] == [24702, 2048]


def test_fit_without_target(replica_client: TestClient):
    body = replica_client.get("/api/fits/40", headers=ALICE).json()
    assert {k: body[k] for k in FIT_40} == FIT_40


@pytest.mark.parametrize(
    ("fits_on_mkt", "target", "expected"),
    [(7, 20, 35), (30, 20, 100), (0, 20, 0), (5, None, None), (5, 0, None), (None, 20, None)],
)
def test_readiness_pct(fits_on_mkt: int | None, target: int | None, expected: int | None):
    assert readiness_pct(fits_on_mkt, target) == expected


def test_doctrine_name_uses_most_common_then_first():
    assert doctrine_name(["Special Fits", "special fits", "Special Fits"]) == "Special Fits"
    assert doctrine_name(["SUBS - WC Maelstroms", "WC-EN Shield DPS"]) == "SUBS - WC Maelstroms"


def test_fit_detail_uses_canonical_doctrine_name(tmp_path: Path):
    """A fit whose own doctrine_fits row has a dissenting doctrine_name still reports the
    doctrine's canonical (majority) name, matching /api/doctrines."""
    path = tmp_path / "replica.db"
    build_replica(path)
    conn = turso.connect(str(path))
    try:
        conn.execute(
            "INSERT INTO doctrine_fits "
            "(doctrine_name, fit_name, ship_type_id, doctrine_id, fit_id, ship_name, target, "
            "market_flag, friendly_name) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "hurricane fleet",
                "WC Hurricane Third",
                24702,
                21,
                41,
                "Hurricane",
                5,
                "primary",
                None,
            ),
        )
        conn.commit()
    finally:
        conn.close()

    settings = Settings(database_url=f"sqlite+aioturso:///{path}", api_tokens=API_TOKENS)
    with TestClient(create_app(settings)) as client:
        doctrine = client.get("/api/doctrines/21", headers=ALICE).json()
        fit = client.get("/api/fits/41", headers=ALICE).json()
    assert doctrine["name"] == "Hurricane Fleet"
    assert fit["doctrines"][0]["doctrine_name"] == "Hurricane Fleet"
