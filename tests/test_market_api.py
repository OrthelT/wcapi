import pytest
from fastapi.testclient import TestClient

from conftest import ALICE, BOB


@pytest.mark.parametrize(
    "path",
    [
        "/api/market/stats",
        "/api/market/stats/34",
        "/api/market/orders/34",
        "/api/market/history/34",
        "/api/market/watchlist",
    ],
)
def test_market_routes_require_markets_feature(replica_client: TestClient, path: str):
    assert replica_client.get(path).status_code == 401
    assert replica_client.get(path, headers=BOB).status_code == 403
    assert replica_client.get(path, headers=ALICE).status_code == 200


def test_freshness_needs_only_a_valid_token(replica_client: TestClient):
    assert replica_client.get("/api/freshness").status_code == 401
    r = replica_client.get("/api/freshness", headers=BOB)
    assert r.status_code == 200
    assert r.json()["tables"] == [
        {"table": "doctrines", "updated_at": "2026-11-25T07:26:41.701424Z"},
        {"table": "jita_prices", "updated_at": "2026-11-25T06:35:30.278479Z"},
        {"table": "market_history", "updated_at": "2026-11-24T12:40:07.205286Z"},
        {"table": "marketorders", "updated_at": "2026-11-25T07:26:40.250136Z"},
        {"table": "marketstats", "updated_at": "2026-11-25T07:26:41.223725Z"},
    ]


def test_stats_lists_all_with_freshness_and_cache_headers(replica_client: TestClient):
    r = replica_client.get("/api/market/stats", headers=ALICE)
    body = r.json()
    assert body["updated_at"] == "2026-11-25T07:26:41.223725Z"
    assert [i["type_id"] for i in body["items"]] == [34, 35, 2048, 24702]
    assert body["items"][0] == {
        "type_id": 34,
        "type_name": "Tritanium",
        "group_id": 18,
        "group_name": "Mineral",
        "category_id": 4,
        "category_name": "Material",
        "price": 5.0,
        "min_price": 4.5,
        "avg_price": 4.8,
        "avg_volume": 478386477.0,
        "total_volume_remain": 1500000,
        "days_remaining": 1.8,
    }
    assert r.headers["ETag"]
    assert "max-age" in r.headers["Cache-Control"]


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"category_id": 4}, [34, 35]),
        ({"category_id": [4, 6]}, [34, 35, 24702]),
        ({"group_id": 18, "type_id": 34}, [34]),
        ({"type_id": [34, 2048]}, [34, 2048]),
        ({"category_id": 4, "type_id": 2048}, []),
    ],
)
def test_stats_filters(replica_client: TestClient, params: dict, expected: list[int]):
    r = replica_client.get("/api/market/stats", params=params, headers=ALICE)
    assert [i["type_id"] for i in r.json()["items"]] == expected


def test_stats_etag_returns_304(replica_client: TestClient):
    etag = replica_client.get("/api/market/stats", headers=ALICE).headers["ETag"]
    r = replica_client.get("/api/market/stats", headers={**ALICE, "If-None-Match": etag})
    assert r.status_code == 304
    assert r.headers["ETag"] == etag


def test_stat_detail_includes_jita_prices(replica_client: TestClient):
    body = replica_client.get("/api/market/stats/34", headers=ALICE).json()
    assert body["updated_at"] == "2026-11-25T07:26:41.223725Z"
    assert body["type_name"] == "Tritanium"
    assert body["jita"] == {
        "sell_price": 4.212683591057176,
        "buy_price": 3.90466724884214,
        "updated_at": "2026-11-25T06:35:24.744715Z",
    }


def test_stat_detail_without_jita_price_and_unknown_type(replica_client: TestClient):
    assert replica_client.get("/api/market/stats/35", headers=ALICE).json()["jita"] is None
    assert replica_client.get("/api/market/stats/999", headers=ALICE).status_code == 404


def test_orders_sorted_best_price_first(replica_client: TestClient):
    body = replica_client.get("/api/market/orders/34", headers=ALICE).json()
    assert body["type_id"] == 34
    assert body["updated_at"] == "2026-11-25T07:26:40.250136Z"
    assert [o["price"] for o in body["sell"]] == [4.5, 5.0]
    assert [o["price"] for o in body["buy"]] == [4.1, 3.9]
    assert body["sell"][0] == {
        "order_id": 1002,
        "price": 4.5,
        "volume_remain": 500000,
        "issued": "2026-11-12T08:38:20Z",
        "duration": 90,
    }


def test_orders_side_filter(replica_client: TestClient):
    sell = replica_client.get("/api/market/orders/34?side=sell", headers=ALICE).json()
    assert [o["order_id"] for o in sell["sell"]] == [1002, 1001]
    assert sell["buy"] is None
    buy = replica_client.get("/api/market/orders/34?side=buy", headers=ALICE).json()
    assert sell["buy"] is None and buy["sell"] is None
    assert [o["order_id"] for o in buy["buy"]] == [1004, 1003]
    assert replica_client.get("/api/market/orders/34?side=x", headers=ALICE).status_code == 422


def test_orders_for_type_without_orders_are_empty(replica_client: TestClient):
    body = replica_client.get("/api/market/orders/35", headers=ALICE).json()
    assert body["sell"] == [] and body["buy"] == []


def test_history_window_ends_at_latest_day(replica_client: TestClient):
    body = replica_client.get("/api/market/history/34?days=2", headers=ALICE).json()
    assert body["type_id"] == 34
    assert body["updated_at"] == "2026-11-24T12:40:07.205286Z"
    assert body["history"] == [
        {
            "date": "2026-11-23",
            "average": 4.8,
            "volume": 950000,
            "highest": 5.0,
            "lowest": 4.6,
            "order_count": 130,
        },
        {
            "date": "2026-11-24",
            "average": 4.9,
            "volume": 990000,
            "highest": 5.1,
            "lowest": 4.7,
            "order_count": 125,
        },
    ]


def test_history_defaults_and_bounds(replica_client: TestClient):
    body = replica_client.get("/api/market/history/34", headers=ALICE).json()
    assert [d["date"] for d in body["history"]] == ["2026-11-22", "2026-11-23", "2026-11-24"]
    for days in (0, 731):
        url = f"/api/market/history/34?days={days}"
        assert replica_client.get(url, headers=ALICE).status_code == 422
    empty = replica_client.get("/api/market/history/999", headers=ALICE).json()
    assert empty["history"] == []


def test_watchlist(replica_client: TestClient):
    body = replica_client.get("/api/market/watchlist", headers=ALICE).json()
    assert body["items"] == [
        {
            "type_id": 34,
            "type_name": "Tritanium",
            "group_id": 18,
            "group_name": "Mineral",
            "category_id": 4,
            "category_name": "Material",
        },
        {
            "type_id": 24702,
            "type_name": "Hurricane",
            "group_id": 419,
            "group_name": "Combat Battlecruiser",
            "category_id": 6,
            "category_name": "Ship",
        },
    ]
