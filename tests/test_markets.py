"""Serving more than one market: choosing it over REST and MCP, and a market with no replica."""

from collections.abc import Iterator
from pathlib import Path

import pytest
import turso
from fastapi.testclient import TestClient

from conftest import ALICE, API_TOKENS, BOB, build_replica
from test_mcp import _call_tool, _rpc
from wcapi.api.main import create_app
from wcapi.config import Settings
from wcapi.markets import MarketsFileError, load_markets

SETTINGS_FILE = Path(__file__).parent.parent / "settings.toml"
REPLICA_ENDPOINTS = [
    "/api/freshness",
    "/api/market/stats",
    "/api/market/stats/34",
    "/api/market/orders/34",
    "/api/market/history/34",
    "/api/market/watchlist",
    "/api/doctrines",
    "/api/doctrines/21",
    "/api/fits/39",
    "/api/hit-list",
]
# Every tool that reads a replica, with the arguments it needs.
REPLICA_TOOLS = {
    "get_freshness": {},
    "search_market_items": {},
    "get_market_item": {"type_id": 34},
    "get_order_book": {"type_id": 34},
    "get_market_history": {"type_id": 34},
    "get_watchlist": {},
    "get_low_stock_items": {},
    "get_market_movers": {},
    "price_items": {"items": [{"type_id": 34}]},
    "list_doctrines": {},
    "get_doctrine": {"doctrine_id": 21},
    "get_fit": {"fit_id": 39},
    "get_doctrine_gaps": {},
    "get_doctrine_item_demand": {},
    "get_item_doctrine_usage": {"type_id": 24702},
    "get_fit_cost": {"fit_id": 39},
    "get_hit_list": {},
}


def build_deployment_replica(directory: Path) -> None:
    """The same rows as the primary market, except that everything a response shows differs."""
    path = directory / "wcmktnorth2.db"
    build_replica(path)
    conn = turso.connect(str(path))
    try:
        conn.execute("UPDATE updatelog SET timestamp = '2026-12-30 19:24:08.000000'")
        conn.execute("UPDATE marketstats SET price = 7.5 WHERE type_id = 34")
        conn.execute("UPDATE watchlist SET type_name = 'Tritanium (X47)' WHERE type_id = 34")
        conn.commit()
    finally:
        conn.close()
    (directory / "wcmktnorth2.db-info").touch()  # Turso writes it after the first download


@pytest.fixture
def client(replica_url: str, tmp_path: Path) -> Iterator[TestClient]:
    """Both markets configured; the deployment market's replica is not there yet."""
    settings = Settings(replica_path=str(tmp_path / "replica.db"), api_tokens=API_TOKENS)
    with TestClient(create_app(settings)) as c:
        yield c


def test_repository_settings_file_lists_both_markets():
    markets = load_markets(SETTINGS_FILE)
    assert list(markets) == ["primary", "deployment"]
    deployment = markets["deployment"]
    assert deployment.structure_id == 1041669946862
    assert deployment.turso_url_env == "TURSO_WCMKTNORTH_URL"
    assert deployment.turso_token_env == "TURSO_WCMKTNORTH_TOKEN"


@pytest.mark.parametrize("text", [None, "[markets", "", "[markets.primary]\nname = 'x'\n"])
def test_unusable_settings_file_is_reported(tmp_path: Path, text: str | None):
    path = tmp_path / "settings.toml"
    if text is not None:
        path.write_text(text)
    with pytest.raises(MarketsFileError, match="settings.toml"):
        load_markets(path)


def test_markets_endpoint_needs_only_a_valid_token(client: TestClient):
    assert client.get("/api/markets").status_code == 401
    body = client.get("/api/markets", headers=BOB).json()
    assert [(m["market"], m["short_name"]) for m in body["markets"]] == [
        ("primary", "4H"),
        ("deployment", "X47"),
    ]


@pytest.mark.parametrize("path", REPLICA_ENDPOINTS)
def test_every_endpoint_reads_the_chosen_market(client: TestClient, tmp_path: Path, path: str):
    build_deployment_replica(tmp_path)
    default = client.get(path, headers=ALICE)
    primary = client.get(path, params={"market": "primary"}, headers=ALICE)
    deployment = client.get(path, params={"market": "deployment"}, headers=ALICE)
    assert default.status_code == deployment.status_code == 200
    assert default.json() == primary.json() != deployment.json()
    assert default.headers["etag"] != deployment.headers["etag"]


def test_every_tool_reads_the_chosen_market(client: TestClient, tmp_path: Path):
    build_deployment_replica(tmp_path)
    tools = _rpc(client, "tools/list").json()["result"]["tools"]
    assert {t["name"] for t in tools} == {"list_markets", *REPLICA_TOOLS}
    for name, arguments in REPLICA_TOOLS.items():
        _, default = _call_tool(client, name, arguments)
        _, primary = _call_tool(client, name, {**arguments, "market": "primary"})
        is_err, deployment = _call_tool(client, name, {**arguments, "market": "deployment"})
        assert not is_err, (name, deployment)
        assert default == primary != deployment, name


def test_market_without_a_replica_is_unavailable_until_the_download_ends(
    client: TestClient, tmp_path: Path
):
    stats, params = "/api/market/stats/34", {"market": "deployment"}
    assert client.get(stats, params=params, headers=ALICE).status_code == 503
    # During the first download the database file exists but the -info file does not.
    (tmp_path / "wcmktnorth2.db").write_bytes(b"")
    r = client.get(stats, params=params, headers=ALICE)
    assert r.status_code == 503 and "deployment" in r.json()["detail"]
    assert (tmp_path / "wcmktnorth2.db").read_bytes() == b""  # not opened
    is_err, message = _call_tool(client, "get_freshness", params)
    assert is_err and "no data yet" in message
    assert client.get(stats, headers=ALICE).status_code == 200

    (tmp_path / "wcmktnorth2.db").unlink()
    build_deployment_replica(tmp_path)  # served without restarting the API
    assert client.get(stats, params=params, headers=ALICE).json()["price"] == 7.5


def test_unknown_market_names_the_valid_ones(client: TestClient):
    path, params = "/api/market/stats", {"market": "X47"}
    assert client.get(path, params=params).status_code == 401  # the token is checked first
    assert client.get("/api/freshness", params=params).status_code == 401
    r = client.get(path, params=params, headers=ALICE)
    assert r.status_code == 422
    [error] = r.json()["detail"]
    assert error["loc"] == ["query", "market"]
    assert "deployment (X47L-Q - Rogue Threshold)" in error["msg"]
    is_err, message = _call_tool(client, "get_freshness", params)
    assert is_err and "deployment (X47L-Q - Rogue Threshold)" in message


def test_mcp_instructions_and_list_markets_name_the_markets(client: TestClient):
    init = _rpc(
        client,
        "initialize",
        {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "0.1"},
        },
    )
    assert "deployment = X47L-Q - Rogue Threshold" in init.json()["result"]["instructions"]
    is_err, body = _call_tool(client, "list_markets", headers=BOB)
    assert not is_err
    assert body == client.get("/api/markets", headers=BOB).json()
