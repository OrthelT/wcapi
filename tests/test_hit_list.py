"""The doctrine Hit List over REST (`/api/hit-list`) and MCP (`get_hit_list`).

The seed gives the primary market one fit with a target: fit 39, 20 Hurricanes, each with one
Hurricane hull (15 on sale) and one Damage Control II (300 on sale). Fit 40 has no target.
"""

import datetime as dt
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import turso
from fastapi.testclient import TestClient

from conftest import ALICE, API_TOKENS, BOB, build_sde_replica
from test_markets import build_deployment_replica
from test_mcp import _call_tool
from wcapi.api.main import create_app
from wcapi.api.openapi import render
from wcapi.api.routers.hit_list import coverage_need, urgency_band
from wcapi.config import Settings

URL = "/api/hit-list"
HURRICANE, DAMAGE_CONTROL, HARDENER, OTHER_HARDENER = 24702, 2048, 13984, 17838

HURRICANE_ITEM = {
    "type_id": HURRICANE,
    "type_name": "Hurricane",
    "group_name": "Combat Battlecruiser",
    "category_name": "Ship",
    "is_buildable": None,
    "urgency": "understocked",
    "stock": 15,
    "target_qty": 20,
    "target_pct": 75.0,
    "days_remaining": None,
    "need_target": 5,
    "need_coverage": None,
    "buy_qty": 5,
    "fit_count": 1,
    "ships": [{"ship_name": "Hurricane", "fits_available": 15}],
    "fits": None,
}


@pytest.fixture
def client(replica_url: str, tmp_path: Path) -> Iterator[TestClient]:
    """Both markets configured, with every replica in `tmp_path`; a test adds the deployment
    market's replica and the SDE replica."""
    settings = Settings(replica_path=str(tmp_path / "replica.db"), api_tokens=API_TOKENS)
    with TestClient(create_app(settings)) as c:
        yield c


def execute(path: Path, *statements: str) -> None:
    conn = turso.connect(str(path))
    try:
        for statement in statements:
            conn.execute(statement)
        conn.commit()
    finally:
        conn.close()


def day(days_ago: int) -> str:
    """A market_history date that many days before now, in the replica's text format."""
    date = dt.datetime.now(dt.UTC) - dt.timedelta(days=days_ago)
    return date.strftime("%Y-%m-%d 00:00:00.000000")


def sales(type_id: int, volume: int, days_ago: int = 1) -> str:
    return (
        "INSERT INTO market_history (date, type_id, type_name, average, volume, highest, lowest,"
        f" order_count, timestamp) VALUES ('{day(days_ago)}', '{type_id}', 'x', 1.0, {volume},"
        f" 1.0, 1.0, 1, '{day(0)}')"
    )


def fit_item(fit_id: int, type_id: int, name: str, fit_qty: int, category: str = "Module") -> str:
    return (
        "INSERT INTO doctrines (fit_id, ship_id, ship_name, type_id, type_name, fit_qty,"
        " fits_on_mkt, total_stock, group_name, category_name) VALUES"
        f" ({fit_id}, 24702, 'Hurricane', {type_id}, '{name}', {fit_qty}, 0, 0, 'Group',"
        f" '{category}')"
    )


def target(fit_id: int, fit_name: str, ship_target: int) -> str:
    return (
        "INSERT INTO ship_targets (fit_id, fit_name, ship_id, ship_name, ship_target, created_at)"
        f" VALUES ({fit_id}, '{fit_name}', 24702, 'Hurricane', {ship_target},"
        " '2026-05-16 21:41:09')"
    )


def stock(type_id: int, units: int) -> str:
    return (
        f"INSERT INTO marketstats VALUES ({type_id}, {units}, 1.0, 1.0, 1.0, 1.0, 1, 'x', 'Group',"
        " 7, 'Module', 1.0, '2026-11-25 07:26:40.898904')"
    )


def hit_list(client: TestClient, **params: Any) -> dict[str, Any]:
    r = client.get(URL, params=params, headers=ALICE)
    assert r.status_code == 200, r.text
    return r.json()


def by_id(body: dict[str, Any]) -> dict[int, dict[str, Any]]:
    return {item["type_id"]: item for item in body["items"]}


def type_ids(body: dict[str, Any]) -> list[int]:
    return [item["type_id"] for item in body["items"]]


def test_requires_doctrines_feature(client: TestClient):
    assert client.get(URL).status_code == 401
    assert client.get(URL, headers=BOB).status_code == 403
    assert client.get(URL, headers=ALICE).status_code == 200


def test_defaults_show_the_items_that_need_restock(client: TestClient):
    """The seed's market_history is older than 30 days and there is no SDE replica, so sales
    and is_buildable are unknown: the quantity to restock is the doctrine shortfall."""
    r = client.get(URL, headers=ALICE)
    assert r.json() == {
        "updated_at": "2026-11-25T07:26:41.223725Z",
        "coverage_days": 14,
        "basis": "target",
        "sales_known": False,
        "buildable_known": False,
        "summary": {"items": 2, "below_target": 1, "under_coverage": None, "out_of_stock": 0},
        "items": [HURRICANE_ITEM],
    }
    assert client.get(URL, headers={**ALICE, "If-None-Match": r.headers["ETag"]}).status_code == 304


def test_show_all_lists_items_at_target_after_items_below_it(client: TestClient):
    body = hit_list(client, show="all")
    assert body["items"] == [
        HURRICANE_ITEM,
        {
            **HURRICANE_ITEM,
            "type_id": DAMAGE_CONTROL,
            "type_name": "Damage Control II",
            "group_name": "Damage Control",
            "category_name": "Module",
            "urgency": "healthy",
            "stock": 300,
            "target_pct": 1500.0,
            "need_target": 0,
            "buy_qty": 0,
        },
    ]


def test_sales_of_the_last_30_days_size_the_coverage_need(client: TestClient, tmp_path: Path):
    # Hurricane sold 60 units in the window: 2 a day. Damage Control II sold 300: 10 a day.
    execute(
        tmp_path / "replica.db",
        sales(HURRICANE, 45, days_ago=1),
        sales(HURRICANE, 15, days_ago=29),
        sales(HURRICANE, 3000, days_ago=40),
        sales(DAMAGE_CONTROL, 300),
    )
    body = hit_list(client, show="all")
    assert (body["sales_known"], body["basis"], body["coverage_days"]) == (True, "max", 14)
    assert body["summary"] == {
        "items": 2,
        "below_target": 1,
        "under_coverage": 1,
        "out_of_stock": 0,
    }
    hurricane, damage_control = by_id(body)[HURRICANE], by_id(body)[DAMAGE_CONTROL]
    # 14 days of 2 a day is 28 units; 15 are on sale.
    assert (hurricane["days_remaining"], hurricane["need_coverage"]) == (7.5, 13)
    assert (hurricane["need_target"], hurricane["buy_qty"]) == (5, 13)
    assert (damage_control["days_remaining"], damage_control["need_coverage"]) == (30.0, 0)

    assert by_id(hit_list(client, basis="target"))[HURRICANE]["buy_qty"] == 5
    assert by_id(hit_list(client, basis="coverage"))[HURRICANE]["buy_qty"] == 13
    week = by_id(hit_list(client, coverage_days=7))[HURRICANE]
    assert (week["need_coverage"], week["buy_qty"]) == (0, 5)

    # 31 days of 10 a day is 310 Damage Control II; 300 are on sale.
    month = hit_list(client, coverage_days=31, show="coverage")
    assert type_ids(month) == [HURRICANE, DAMAGE_CONTROL]
    assert by_id(month)[DAMAGE_CONTROL]["buy_qty"] == 10
    assert type_ids(hit_list(client, coverage_days=31, show="target")) == [HURRICANE]
    assert type_ids(hit_list(client, coverage_days=31, show="needs")) == [
        HURRICANE,
        DAMAGE_CONTROL,
    ]


def test_item_without_sales_has_no_coverage_need(client: TestClient, tmp_path: Path):
    execute(tmp_path / "replica.db", sales(DAMAGE_CONTROL, 300))
    hurricane = by_id(hit_list(client))[HURRICANE]
    assert (hurricane["days_remaining"], hurricane["need_coverage"]) == (None, 0)


def test_unknown_sales_never_show_as_a_coverage_need(client: TestClient):
    body = hit_list(client, show="coverage", basis="coverage")
    assert (body["sales_known"], body["basis"], body["items"]) == (False, "target", [])


def test_coverage_need_rounds_before_rounding_up():
    assert 31 / 30 * 30 > 31  # 31.000000000000004
    assert coverage_need(31 / 30, 30, stock=0) == 31
    assert coverage_need(0.5, 15, stock=0) == 8
    assert coverage_need(2.0, 14, stock=100) == 0


@pytest.mark.parametrize(
    ("target_pct", "expected"),
    [
        (None, None),
        (0.0, "critical"),
        (19.994, "critical"),
        (19.996, "understocked"),  # shown as 20.0
        (79.994, "understocked"),
        (79.996, "healthy"),  # shown as 80.0
        (1500.0, "healthy"),
    ],
)
def test_urgency_band(target_pct: float | None, expected: str | None):
    assert urgency_band(target_pct) == expected


def test_target_is_the_largest_requirement_of_the_fits_in_scope(client: TestClient, tmp_path: Path):
    """Fits draw on the same stock: two fits needing 20 and 50 of an item need 50, not 70."""
    execute(tmp_path / "replica.db", target(40, "WC Hurricane Alt", 25))
    items = by_id(hit_list(client, show="all"))
    # Fit 39 needs 20 hulls and 20 Damage Control II; fit 40 needs 25 and 2 × 25.
    assert (items[HURRICANE]["target_qty"], items[HURRICANE]["fit_count"]) == (25, 2)
    assert (items[DAMAGE_CONTROL]["target_qty"], items[DAMAGE_CONTROL]["fit_count"]) == (50, 2)

    one_fit = by_id(hit_list(client, show="all", fit_id=39))
    assert (one_fit[HURRICANE]["target_qty"], one_fit[HURRICANE]["fit_count"]) == (20, 1)
    # Doctrine 30 holds only fit 39; doctrine 21 holds both.
    assert by_id(hit_list(client, show="all", doctrine_id=30)) == one_fit
    assert by_id(hit_list(client, show="all", doctrine_id=21)) == items
    other_fit = by_id(hit_list(client, show="all", doctrine_id=21, fit_id=40))
    assert other_fit[DAMAGE_CONTROL]["target_qty"] == 50

    for unknown in ({"doctrine_id": 999}, {"fit_id": 999}, {"doctrine_id": 30, "fit_id": 40}):
        body = hit_list(client, show="all", **unknown)
        assert (body["items"], body["summary"]["items"]) == ([], 0)


def test_only_fits_flagged_for_the_market_or_both_count(client: TestClient, tmp_path: Path):
    build_deployment_replica(tmp_path)
    fit_41 = (
        "INSERT INTO doctrine_fits (doctrine_name, fit_name, ship_type_id, doctrine_id, fit_id,"
        " ship_name, target, market_flag) VALUES"
        " ('Hurricane Fleet', 'X47 only', 24702, 21, 41, 'Hurricane', 1, 'deployment')",
        target(41, "X47 only", 100),
        fit_item(41, HURRICANE, "Hurricane", 1, category="Ship"),
    )
    for replica in ("replica.db", "wcmktnorth2.db"):
        execute(tmp_path / replica, *fit_41)
    assert by_id(hit_list(client))[HURRICANE]["target_qty"] == 20
    # In the deployment market fit 39 counts through doctrine 30, and fit 41 is flagged for it.
    deployment = by_id(hit_list(client, market="deployment"))[HURRICANE]
    assert (deployment["target_qty"], deployment["fit_count"]) == (100, 2)


def test_stock_counts_interchangeable_faction_modules_together(client: TestClient, tmp_path: Path):
    """The seed's module_equivalents group holds both hardeners. The fit uses one of them."""
    execute(
        tmp_path / "replica.db",
        fit_item(39, HARDENER, "Dark Blood Thermal Armor Hardener", 2),
        stock(HARDENER, 4),
        stock(OTHER_HARDENER, 6),
    )
    body = hit_list(client, show="all", include_fits=True)
    hardener = by_id(body)[HARDENER]
    assert (hardener["stock"], hardener["target_qty"], hardener["need_target"]) == (10, 40, 30)
    assert (hardener["target_pct"], hardener["urgency"]) == (25.0, "understocked")
    # 10 hardeners supply 5 fits, so 5 complete fits are available, whatever the hull count.
    assert hardener["fits"][0]["fits_supplied"] == 5
    assert {i["ships"][0]["fits_available"] for i in body["items"]} == {5}
    assert type_ids(body) == [HARDENER, HURRICANE, DAMAGE_CONTROL]


def test_item_without_market_stats_is_out_of_stock(client: TestClient, tmp_path: Path):
    execute(tmp_path / "replica.db", fit_item(39, 99, "Not On Sale", 1))
    body = hit_list(client)
    missing = body["items"][0]
    assert (missing["type_id"], missing["stock"], missing["need_target"]) == (99, 0, 20)
    assert (missing["target_pct"], missing["urgency"]) == (0.0, "critical")
    assert missing["ships"] == [{"ship_name": "Hurricane", "fits_available": 0}]
    assert body["summary"]["out_of_stock"] == 1
    assert type_ids(hit_list(client, urgency="critical")) == [99]
    assert type_ids(hit_list(client, urgency="understocked")) == [HURRICANE]


def test_unreadable_stock_is_an_error_not_an_empty_market(client: TestClient, tmp_path: Path):
    execute(tmp_path / "replica.db", "DELETE FROM marketstats")
    r = client.get(URL, headers=ALICE)
    assert r.status_code == 503 and "stock" in r.json()["detail"]
    is_err, message = _call_tool(client, "get_hit_list")
    assert is_err and "stock" in message


def test_market_without_doctrine_fits_has_an_empty_hit_list(client: TestClient, tmp_path: Path):
    execute(tmp_path / "replica.db", "DELETE FROM ship_targets", "DELETE FROM marketstats")
    body = hit_list(client, show="all")
    assert (body["items"], body["sales_known"], body["buildable_known"]) == ([], True, True)
    assert body["summary"] == {
        "items": 0,
        "below_target": 0,
        "under_coverage": 0,
        "out_of_stock": 0,
    }


def test_item_filters(client: TestClient):
    both = [HURRICANE, DAMAGE_CONTROL]
    for params, expected in [
        ({"type_id": [DAMAGE_CONTROL, 999]}, [DAMAGE_CONTROL]),
        ({"type_id": both}, both),
        ({"search": "CONTROL"}, [DAMAGE_CONTROL]),
        ({"search": " hurri "}, [HURRICANE]),
        ({"search": "%"}, []),
        ({"category": "ship"}, [HURRICANE]),
        ({"category": ["Ship", "Module"]}, both),
        ({"category": "Drone"}, []),
        ({"urgency": "healthy"}, [DAMAGE_CONTROL]),
        ({"urgency": "understocked"}, [HURRICANE]),
        ({"urgency": "critical"}, []),
        ({"category": "Ship", "search": "control"}, []),
    ]:
        body = hit_list(client, show="all", **params)
        assert type_ids(body) == expected, params
        # The summary counts what the filters match, before `show`.
        assert body["summary"]["items"] == len(expected), params
    assert hit_list(client, show="target", category="Module")["summary"]["items"] == 1


def test_source_filter_reads_is_buildable_from_the_sde_replica(client: TestClient, tmp_path: Path):
    unknown = hit_list(client, show="all", source="buildable")
    assert (unknown["buildable_known"], unknown["items"]) == (False, [])

    execute(tmp_path / "replica.db", fit_item(39, 99, "No Flag", 1))
    rows = [(HURRICANE, "Hurricane", 1), (DAMAGE_CONTROL, "Damage Control II", 0), (99, "x", None)]
    build_sde_replica(tmp_path / "sdelite2.db", rows)  # used without restarting the API
    body = hit_list(client, show="all")
    assert body["buildable_known"] is True
    assert {i["type_id"]: i["is_buildable"] for i in body["items"]} == {
        HURRICANE: True,
        DAMAGE_CONTROL: False,
        99: None,
    }
    assert type_ids(hit_list(client, show="all", source="buildable")) == [HURRICANE]
    assert type_ids(hit_list(client, show="all", source="faction_meta")) == [DAMAGE_CONTROL]


def test_include_fits_lists_every_fit_that_uses_an_item(client: TestClient, tmp_path: Path):
    execute(tmp_path / "replica.db", target(40, "WC Hurricane Alt", 25))
    body = hit_list(client, show="all", include_fits=True, type_id=DAMAGE_CONTROL)
    [damage_control] = body["items"]
    hurricane_fleet = {"doctrine_id": 21, "doctrine_name": "Hurricane Fleet"}
    assert damage_control["fits"] == [
        {
            "fit_id": 40,
            "fit_name": "WC Hurricane Alt",
            "ship_type_id": 24702,
            "ship_name": "Hurricane",
            "doctrines": [{**hurricane_fleet, "market_flag": "both", "friendly_name": None}],
            "fit_qty": 2,
            "target": 25,
            "required_qty": 50,
            "fits_supplied": 150,
            "fits_available": 15,
            "cover_pct": 100.0,
        },
        {
            "fit_id": 39,
            "fit_name": "WC Hurricane",
            "ship_type_id": 24702,
            "ship_name": "Hurricane",
            "doctrines": [
                {**hurricane_fleet, "market_flag": "primary", "friendly_name": "Hurricane"},
                {
                    "doctrine_id": 30,
                    "doctrine_name": "冬季飓风",
                    "market_flag": "deployment",
                    "friendly_name": "Hurricane",
                },
            ],
            "fit_qty": 1,
            "target": 20,
            "required_qty": 20,
            "fits_supplied": 300,
            "fits_available": 15,
            "cover_pct": 100.0,
        },
    ]
    # Both fits fly the same ship with the same count, so the ship is listed once.
    assert damage_control["ships"] == [{"ship_name": "Hurricane", "fits_available": 15}]
    [hurricane] = hit_list(client, include_fits=True, fit_id=39)["items"]
    assert [f["cover_pct"] for f in hurricane["fits"]] == [75.0]


@pytest.mark.parametrize(
    "params",
    [
        {"coverage_days": 0},
        {"coverage_days": 91},
        {"show": "everything"},
        {"source": "faction"},
        {"urgency": "low"},
        {"basis": "sum"},
        {"market": "X47"},
    ],
)
def test_invalid_parameters_are_rejected(client: TestClient, params: dict[str, Any]):
    assert client.get(URL, params=params, headers=ALICE).status_code == 422


def test_openapi_lists_each_parameter_once_with_the_page_defaults():
    parameters = json.loads(render())["paths"][URL]["get"]["parameters"]
    defaults = {p["name"]: p["schema"].get("default") for p in parameters}
    assert len(defaults) == len(parameters)
    assert defaults == {
        "market": "primary",
        "doctrine_id": None,
        "fit_id": None,
        "type_id": None,
        "search": None,
        "category": None,
        "coverage_days": 14,
        "show": "needs",
        "source": "all",
        "urgency": "all",
        "basis": "max",
        "include_fits": False,
    }


def test_mcp_tool_returns_the_same_hit_list(client: TestClient, tmp_path: Path):
    execute(tmp_path / "replica.db", sales(HURRICANE, 60), sales(DAMAGE_CONTROL, 300))
    rest = hit_list(
        client,
        show="all",
        basis="coverage",
        coverage_days=31,
        include_fits=True,
        type_id=[HURRICANE, DAMAGE_CONTROL],
        category=["Ship", "Module"],
        search="a",
        doctrine_id=21,
        fit_id=39,
    )
    is_err, tool = _call_tool(
        client,
        "get_hit_list",
        {
            "show": "all",
            "basis": "coverage",
            "coverage_days": 31,
            "include_fits": True,
            "type_ids": [HURRICANE, DAMAGE_CONTROL],
            "categories": ["Ship", "Module"],
            "search": "a",
            "doctrine_id": 21,
            "fit_id": 39,
        },
    )
    assert not is_err, tool
    assert (tool.pop("total_items"), tool.pop("returned")) == (2, 2)
    assert tool == rest
    assert [i["buy_qty"] for i in rest["items"]] == [47, 10]

    is_err, first = _call_tool(client, "get_hit_list", {"show": "all", "limit": 1})
    assert not is_err
    assert (first["total_items"], first["returned"], type_ids(first)) == (2, 1, [HURRICANE])
    assert first["summary"]["items"] == 2

    is_err, message = _call_tool(client, "get_hit_list", {"coverage_days": 0})
    assert is_err and "coverage_days" in message
    is_err, message = _call_tool(client, "get_hit_list", headers=BOB)
    assert is_err and "DOCTRINES" in message
