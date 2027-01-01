"""`is_buildable` in price_items: read from the SDE replica, next to the market replicas."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import turso
from fastapi.testclient import TestClient
from sqlalchemy import event, inspect

from conftest import API_TOKENS, build_sde_replica
from test_markets import build_deployment_replica
from test_mcp import _call_tool, _rpc
from wcapi.api.main import create_app
from wcapi.config import Settings
from wcapi.db.sde import SdeType
from wcapi.db.session import make_engine

SDE_ROWS: list[tuple[int, str, int | None]] = [
    (34, "Tritanium", 0),
    (2048, "Damage Control II", 1),
    (24702, "Hurricane", 1),
    (30370, "Fullerite-C50", None),
    (638, "Raven", 1),  # in no market table
    (100, "Same Flag", 1),
    (101, "Same Flag", 1),
    (102, "Mixed Flags", 1),
    (103, "Mixed Flags", 0),
]
# Pyerite (35) is in marketstats but not in the SDE rows above.
ITEMS: list[dict[str, Any]] = [
    {"type_id": 24702, "quantity": 20},
    {"type_name": "hurricane", "quantity": 1},
    {"type_id": 34, "quantity": 10},
    {"type_name": " Tritanium "},
    {"type_id": 35, "quantity": 7},
    {"type_id": 30370},
    {"type_id": 638},
    {"type_name": "Raven"},
    {"type_id": 999999},
    {"type_name": "Nonexistent Item"},
]
FLAGS = [True, True, False, False, None, None, True, True, None, None]


@pytest.fixture
def client(replica_url: str, tmp_path: Path) -> Iterator[TestClient]:
    """The primary market only; a test adds the SDE replica."""
    settings = Settings(replica_path=str(tmp_path / "replica.db"), api_tokens=API_TOKENS)
    with TestClient(create_app(settings)) as c:
        yield c


@pytest.fixture
def sde(tmp_path: Path) -> Path:
    path = tmp_path / "sdelite2.db"
    build_sde_replica(path, SDE_ROWS)
    return path


def price(client: TestClient, items: list[dict[str, Any]], **arguments: Any) -> dict[str, Any]:
    is_err, body = _call_tool(client, "price_items", {"items": items, **arguments})
    assert not is_err, body
    return body


def flags(body: dict[str, Any]) -> list[bool | None]:
    return [item["is_buildable"] for item in body["items"]]


def test_mixed_batch(client: TestClient, sde: Path):
    body = price(client, ITEMS)
    assert flags(body) == FLAGS
    # Raven has no local or Jita price: only is_buildable is known.
    raven = body["items"][6]
    assert (raven["type_id"], raven["found"], raven["local_unit_price"]) == (638, False, None)


def test_jita_price_without_local_market_data(client: TestClient, sde: Path, tmp_path: Path):
    conn = turso.connect(str(tmp_path / "replica.db"))
    conn.execute("INSERT INTO jita_prices (type_id, sell_price, buy_price) VALUES (638, 2e8, 1e8)")
    conn.commit()
    conn.close()
    [raven] = price(client, [{"type_id": 638}])["items"]
    assert raven["found"] is True and raven["local_unit_price"] is None
    assert raven["is_buildable"] is True


def test_types_sharing_a_name(client: TestClient, sde: Path):
    body = price(client, [{"type_name": "Same Flag"}, {"type_name": "Mixed Flags"}])
    assert flags(body) == [True, None]
    assert flags(price(client, [{"type_id": 102}, {"type_id": 103}])) == [True, False]


def test_markets_agree(client: TestClient, sde: Path, tmp_path: Path):
    build_deployment_replica(tmp_path)
    primary = price(client, ITEMS, market="primary")
    deployment = price(client, ITEMS, market="deployment")
    assert flags(primary) == flags(deployment) == FLAGS
    assert primary["items"][2]["local_unit_price"] != deployment["items"][2]["local_unit_price"]


def test_without_an_sde_replica_flags_are_null_and_nothing_else_changes(
    client: TestClient, tmp_path: Path
):
    before = price(client, ITEMS)
    assert flags(before) == [None] * len(ITEMS)
    assert not (tmp_path / "sdelite2.db").exists()  # not created by looking

    (tmp_path / "sdelite2.db").write_bytes(b"")  # the first download is still running
    assert price(client, ITEMS) == before
    assert (tmp_path / "sdelite2.db").read_bytes() == b""  # not opened

    (tmp_path / "sdelite2.db").unlink()
    build_sde_replica(tmp_path / "sdelite2.db", SDE_ROWS)  # used without restarting the API
    after = price(client, ITEMS)
    assert flags(after) == FLAGS
    assert after["summary"] == before["summary"]
    for old, new in zip(before["items"], after["items"], strict=True):
        assert {**old, "is_buildable": None} == {**new, "is_buildable": None}


@pytest.mark.parametrize("broken", ["no column", "no table", "not a database"])
def test_unreadable_sde_replica_leaves_flags_null(
    client: TestClient, tmp_path: Path, caplog: pytest.LogCaptureFixture, broken: str
):
    path = tmp_path / "sdelite2.db"
    if broken == "not a database":
        path.write_bytes(b"garbage" * 1000)
    else:
        conn = turso.connect(str(path))
        table = "sdetypes" if broken == "no column" else "other"
        conn.execute(f"CREATE TABLE {table} (typeID INTEGER PRIMARY KEY, typeName TEXT)")
        conn.commit()
        conn.close()
    (tmp_path / "sdelite2.db-info").touch()
    body = price(client, ITEMS)
    assert flags(body) == [None] * len(ITEMS)
    assert body["items"][0]["local_total"] == 20 * 61000000.0
    assert "cannot read is_buildable" in caplog.text


def test_one_sde_query_for_any_number_of_items(client: TestClient, sde: Path):
    statements: list[str] = []
    engine = client.app.state.databases._sde_engine  # type: ignore[attr-defined]
    event.listen(
        engine.sync_engine,
        "before_cursor_execute",
        lambda _conn, _cur, statement, *_: statements.append(statement),
    )
    price(client, ITEMS[:1])
    assert len(statements) == 1
    statements.clear()
    price(client, ITEMS * 20)  # 200 items, by ID and by name
    assert len(statements) == 1


def test_tool_description_explains_the_values(client: TestClient):
    tools = _rpc(client, "tools/list").json()["result"]["tools"]
    [description] = [t["description"] for t in tools if t["name"] == "price_items"]
    for text in ("is_buildable", "true:", "false:", "null:", "import"):
        assert text in description


async def test_mapped_columns_exist_in_the_fixture_schema(sde: Path):
    engine = make_engine(f"sqlite+aioturso:///{sde}")
    try:
        async with engine.connect() as conn:
            columns = await conn.run_sync(lambda c: inspect(c).get_columns("sdetypes"))
    finally:
        await engine.dispose()
    assert {c.name for c in SdeType.__table__.columns} <= {c["name"] for c in columns}
