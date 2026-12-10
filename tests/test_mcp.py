"""Tests for the stateless Streamable HTTP MCP endpoint at /mcp."""

import json
from typing import Any

from fastapi.testclient import TestClient

from conftest import ALICE, BOB

MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


def _rpc(
    client: TestClient,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    headers: dict[str, str] = ALICE,
    req_id: int = 1,
):
    payload: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        payload["params"] = params
    return client.post("/mcp", json=payload, headers={**MCP_HEADERS, **headers})


def _call_tool(
    client: TestClient,
    name: str,
    arguments: dict[str, Any] | None = None,
    *,
    headers: dict[str, str] = ALICE,
) -> tuple[bool, Any]:
    r = _rpc(
        client,
        "tools/call",
        {"name": name, "arguments": arguments or {}},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    is_error = bool(result.get("isError", False))
    text = result["content"][0]["text"]
    if is_error:
        return True, text
    return False, json.loads(text)


def test_mcp_rejects_missing_or_invalid_token(replica_client: TestClient):
    for bad_headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic abc"}):
        r = _rpc(replica_client, "tools/list", headers=bad_headers)
        assert r.status_code == 401
        assert r.headers["www-authenticate"] == "Bearer"


def test_mcp_initialize_and_list_tools(replica_client: TestClient):
    init = _rpc(
        replica_client,
        "initialize",
        {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "0.1"},
        },
    )
    assert init.status_code == 200
    assert init.json()["result"]["serverInfo"]["name"] == "wcapi"

    listed = _rpc(replica_client, "tools/list")
    assert listed.status_code == 200
    names = {t["name"] for t in listed.json()["result"]["tools"]}
    assert names == {
        "get_freshness",
        "search_market_items",
        "get_market_item",
        "get_order_book",
        "get_market_history",
        "get_watchlist",
        "get_low_stock_items",
        "get_market_movers",
        "price_items",
        "list_doctrines",
        "get_doctrine",
        "get_fit",
        "get_doctrine_gaps",
        "get_doctrine_item_demand",
        "get_item_doctrine_usage",
        "get_fit_cost",
    }


def test_mcp_feature_gating(replica_client: TestClient):
    # Bob has a valid token with no features: freshness works, market and doctrine tools do not.
    is_err, freshness = _call_tool(replica_client, "get_freshness", headers=BOB)
    assert not is_err
    assert len(freshness["tables"]) == 5

    is_err, msg = _call_tool(replica_client, "search_market_items", headers=BOB)
    assert is_err
    assert "MARKETS" in msg

    is_err, msg = _call_tool(replica_client, "list_doctrines", headers=BOB)
    assert is_err
    assert "DOCTRINES" in msg


def test_search_market_items(replica_client: TestClient):
    is_err, data = _call_tool(
        replica_client,
        "search_market_items",
        {"category_name": "material", "sort_by": "price", "descending": True, "limit": 1},
    )
    assert not is_err
    assert data["total_matches"] == 2
    assert data["returned"] == 1
    assert data["items"][0]["type_name"] == "Pyerite"

    is_err, by_query = _call_tool(replica_client, "search_market_items", {"query": "hurri"})
    assert not is_err
    assert [i["type_id"] for i in by_query["items"]] == [24702]


def test_get_market_item_and_jita_markup(replica_client: TestClient):
    is_err, item = _call_tool(replica_client, "get_market_item", {"type_name": "hurricane"})
    assert not is_err
    assert item["type_id"] == 24702
    assert item["jita"]["sell_price"] == 55000000.0
    assert item["jita_sell_markup_pct"] == 10.91

    is_err, by_id = _call_tool(replica_client, "get_market_item", {"type_id": 2048})
    assert not is_err
    assert by_id["type_name"] == "Damage Control II"
    assert by_id["jita"] is None
    assert by_id["jita_sell_markup_pct"] is None

    is_err, msg = _call_tool(replica_client, "get_market_item", {"type_id": 999999})
    assert is_err
    assert "not found" in msg.lower()


def test_get_order_book(replica_client: TestClient):
    is_err, book = _call_tool(replica_client, "get_order_book", {"type_id": 34, "limit": 1})
    assert not is_err
    assert book["total_sell_orders"] == 2
    assert book["total_buy_orders"] == 2
    assert [o["price"] for o in book["sell"]] == [4.5]
    assert [o["price"] for o in book["buy"]] == [4.1]

    is_err, sell_only = _call_tool(
        replica_client, "get_order_book", {"type_id": 34, "side": "sell"}
    )
    assert not is_err
    assert sell_only["buy"] is None
    assert [o["price"] for o in sell_only["sell"]] == [4.5, 5.0]


def test_get_market_history(replica_client: TestClient):
    is_err, hist = _call_tool(replica_client, "get_market_history", {"type_id": 34, "days": 2})
    assert not is_err
    assert len(hist["history"]) == 2
    assert hist["summary"]["days_returned"] == 2
    assert hist["summary"]["total_volume"] == 1940000
    assert hist["summary"]["min_price"] == 4.6
    assert hist["summary"]["max_price"] == 5.1


def test_get_watchlist(replica_client: TestClient):
    is_err, wl = _call_tool(replica_client, "get_watchlist", {"query": "trit"})
    assert not is_err
    assert wl["total_matches"] == 1
    assert wl["items"][0]["type_id"] == 34


def test_doctrines_and_fits(replica_client: TestClient):
    is_err, all_docs = _call_tool(replica_client, "list_doctrines")
    assert not is_err
    assert len(all_docs["doctrines"]) == 2

    is_err, below = _call_tool(replica_client, "list_doctrines", {"only_below_target": True})
    assert not is_err
    # Fit 39 (7/20) is below target in both doctrines; fit 40 has no target and is excluded.
    for doc in below["doctrines"]:
        assert [f["fit_id"] for f in doc["fits"]] == [39]

    is_err, cn_doc = _call_tool(replica_client, "get_doctrine", {"name": "冬季飓风"})
    assert not is_err
    assert cn_doc["doctrine_id"] == 30
    assert cn_doc["fits"][0]["fit_name"] == "WC Hurricane"
    assert cn_doc["fits"][0]["ship_name"] == "Hurricane"

    is_err, fit = _call_tool(replica_client, "get_fit", {"fit_name": "WC Hurricane"})
    assert not is_err
    assert fit["fit_id"] == 39
    assert fit["target"] == 20
    assert fit["fits_on_mkt"] == 7
    assert fit["readiness_pct"] == 35
    assert len(fit["doctrines"]) == 2

    is_err, untargeted = _call_tool(replica_client, "get_fit", {"fit_id": 40})
    assert not is_err
    assert untargeted["target"] is None
    assert untargeted["readiness_pct"] is None


def test_get_doctrine_gaps(replica_client: TestClient):
    is_err, gaps = _call_tool(replica_client, "get_doctrine_gaps", {"max_readiness_pct": 80})
    assert not is_err
    assert gaps["total_gaps"] == 1
    fit = gaps["fits"][0]
    assert fit["fit_id"] == 39
    assert fit["shortfall_fits"] == 13
    assert len(fit["doctrines"]) == 2
    assert [b["type_name"] for b in fit["bottleneck_items"]] == ["Damage Control II", "Hurricane"]
    assert fit["bottleneck_items"][0]["units_needed_for_target"] == 13
    assert fit["bottleneck_items"][1]["units_needed_for_target"] == 5

    # Stricter threshold below 35% returns no gaps.
    is_err, none = _call_tool(replica_client, "get_doctrine_gaps", {"max_readiness_pct": 20})
    assert not is_err
    assert none["total_gaps"] == 0


def test_get_low_stock_items(replica_client: TestClient):
    is_err, low = _call_tool(replica_client, "get_low_stock_items", {"max_days": 2.0})
    assert not is_err
    assert [i["type_name"] for i in low["items"]] == ["Pyerite", "Tritanium"]
    assert low["items"][1]["jita_sell_price"] is not None

    is_err, wl_only = _call_tool(
        replica_client, "get_low_stock_items", {"max_days": 2.0, "only_watchlist": True}
    )
    assert not is_err
    assert [i["type_name"] for i in wl_only["items"]] == ["Tritanium"]


def test_get_market_movers(replica_client: TestClient):
    # Seed has Tritanium on 2026-11-22 (4.7, vol 900k), 23 (4.8, 950k), 24 (4.9, 990k).
    is_err, movers = _call_tool(
        replica_client,
        "get_market_movers",
        {"recent_days": 1, "baseline_days": 2, "metric": "price_change_pct", "direction": "up"},
    )
    assert not is_err
    assert movers["total_matches"] == 1
    trit = movers["items"][0]
    assert trit["type_id"] == 34
    assert trit["recent_avg_price"] == 4.9
    assert trit["baseline_avg_price"] == 4.75
    assert trit["price_change_pct"] > 0
    assert trit["volume_change_pct"] > 0


def test_price_items(replica_client: TestClient):
    is_err, priced = _call_tool(
        replica_client,
        "price_items",
        {
            "items": [
                {"type_name": "Hurricane", "quantity": 20},  # stock is 15 -> exceeds_local_stock
                {"type_id": 2048, "quantity": 5},  # Damage Control II, no Jita row
                {"type_name": "Nonexistent Item", "quantity": 1},
            ]
        },
    )
    assert not is_err
    summary = priced["summary"]
    assert summary["missing_items"] == 1
    assert summary["items_exceeding_stock"] == 1
    assert summary["total_local_isk"] == 20 * 61000000.0 + 5 * 1198900.0
    assert summary["total_jita_sell_isk"] == 20 * 55000000.0
    assert priced["items"][0]["exceeds_local_stock"] is True
    assert priced["items"][1]["exceeds_local_stock"] is False
    assert priced["items"][2]["found"] is False


def test_get_doctrine_item_demand(replica_client: TestClient):
    is_err, demand = _call_tool(replica_client, "get_doctrine_item_demand")
    assert not is_err
    assert demand["total_items"] == 2
    by_id = {i["type_id"]: i for i in demand["items"]}
    assert by_id[24702]["total_units_needed"] == 5
    assert by_id[24702]["jita_sell_price"] == 55000000.0
    assert by_id[2048]["total_units_needed"] == 13
    assert by_id[2048]["fits_bottlenecked_count"] == 1


def test_get_item_doctrine_usage(replica_client: TestClient):
    is_err, usage = _call_tool(
        replica_client, "get_item_doctrine_usage", {"type_name": "Damage Control II"}
    )
    assert not is_err
    assert usage["type_id"] == 2048
    assert usage["fit_count"] == 2
    assert usage["bottlenecked_fit_count"] == 1
    by_fit = {f["fit_id"]: f for f in usage["fits"]}
    assert by_fit[39]["is_bottleneck"] is True
    assert by_fit[40]["is_bottleneck"] is False


def test_get_fit_cost(replica_client: TestClient):
    is_err, fit_cost = _call_tool(replica_client, "get_fit_cost", {"fit_name": "WC Hurricane"})
    assert not is_err
    assert fit_cost["fit_id"] == 39
    cost = fit_cost["cost"]
    assert cost["hull_local_isk"] == 61000000.0
    assert cost["fittings_local_isk"] == 1198900.0
    assert cost["total_local_isk"] == 62198900.0
    assert cost["total_jita_sell_isk"] == 55000000.0
    assert cost["items_missing_jita_price"] == 1
    assert cost["items_out_of_stock"] == 0
