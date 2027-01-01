import logging

import pytest
from pydantic import SecretStr

from wcapi.admin.health import PULL_OK
from wcapi.config import Settings
from wcapi.sync import main as sync_main


class FakeConn:
    def __init__(self, results: list[bool | Exception], checkpoint_error: Exception | None = None):
        self.results = results
        self.closed = False
        self.checkpoints = 0
        self.checkpoint_error = checkpoint_error

    def pull(self) -> bool:
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def checkpoint(self) -> None:
        self.checkpoints += 1
        if self.checkpoint_error:
            raise self.checkpoint_error

    def close(self) -> None:
        self.closed = True


class StopLoop(Exception):
    pass


def make_settings(**overrides) -> Settings:
    values = {
        "turso_url": "libsql://example.turso.io",
        "turso_auth_token": SecretStr("secret-token"),
        "replica_path": "/tmp/replica.db",
        "sync_interval_minutes": 0.5,
    }
    values.update(overrides)
    return Settings(**values)


def run_loop(settings: Settings, conns: list[FakeConn], max_sleeps: int):
    """Run the loop until it has slept `max_sleeps` times; return connect args and sleeps."""
    connects: list[tuple[str, str, str]] = []
    sleeps: list[float] = []

    def connect(path: str, remote_url: str, auth_token: str) -> FakeConn:
        connects.append((path, remote_url, auth_token))
        return conns.pop(0)

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) >= max_sleeps:
            raise StopLoop

    with pytest.raises(StopLoop):
        sync_main.sync_forever(settings, connect=connect, sleep=sleep)
    return connects, sleeps


def test_pulls_then_sleeps_interval_on_one_connection(caplog):
    conn = FakeConn([True, False])
    caplog.set_level(logging.INFO, logger="wcapi.sync")

    connects, sleeps = run_loop(make_settings(), [conn], max_sleeps=2)

    assert connects == [("/tmp/replica.db", "libsql://example.turso.io", "secret-token")]
    assert sleeps == [30, 30]
    assert "changed=True" in caplog.text
    assert "changed=False" in caplog.text
    assert "secret-token" not in caplog.text


def test_checkpoints_after_every_successful_pull():
    # pyturso's sync engine does not checkpoint on its own, so without this the WAL grows forever.
    # It runs after unchanged pulls too, so a WAL left large by an older version shrinks at start.
    conn = FakeConn([True, False])

    run_loop(make_settings(), [conn], max_sleeps=2)

    assert conn.checkpoints == 2


def test_checkpoint_error_keeps_connection(caplog):
    conn = FakeConn([True, True], checkpoint_error=OSError("database is busy"))

    connects, _ = run_loop(make_settings(), [conn], max_sleeps=2)

    assert len(connects) == 1
    assert not conn.closed
    assert "checkpoint failed" in caplog.text


def test_pull_error_skips_checkpoint():
    first = FakeConn([OSError("network down")])
    second = FakeConn([True])

    run_loop(make_settings(), [first, second], max_sleeps=2)

    assert first.checkpoints == 0
    assert second.checkpoints == 1


def test_pull_error_reconnects_on_next_iteration(caplog):
    first = FakeConn([OSError("network down")])
    second = FakeConn([True])

    connects, sleeps = run_loop(make_settings(), [first, second], max_sleeps=2)

    assert first.closed
    assert len(connects) == 2
    assert sleeps == [30, 30]
    assert "pull failed" in caplog.text


def test_connect_error_is_logged_and_retried(caplog):
    attempts = 0

    def connect(path: str, remote_url: str, auth_token: str) -> FakeConn:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("dns failure")
        return FakeConn([False])

    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) >= 2:
            raise StopLoop

    with pytest.raises(StopLoop):
        sync_main.sync_forever(make_settings(), connect=connect, sleep=sleep)

    assert attempts == 2
    assert "connect failed" in caplog.text


@pytest.mark.parametrize(
    ("missing", "value"),
    [
        ("turso_url", None),
        ("turso_url", ""),
        ("turso_auth_token", None),
        ("turso_auth_token", SecretStr("")),
    ],
)
def test_requires_turso_settings(missing, value):
    settings = make_settings(**{missing: value})
    with pytest.raises(SystemExit, match=f"WCAPI_{missing.upper()}"):
        sync_main.sync_forever(settings, connect=lambda *a: FakeConn([]), sleep=lambda s: None)


NORTH_URL = "libsql://north.turso.io"


def configure_deployment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TURSO_WCMKTNORTH_URL", NORTH_URL)
    monkeypatch.setenv("TURSO_WCMKTNORTH_TOKEN", "north-secret")


def test_syncs_each_configured_market_into_its_own_replica(monkeypatch, caplog):
    configure_deployment(monkeypatch)
    caplog.set_level(logging.INFO, logger="wcapi.sync")
    primary, deployment = FakeConn([True, False]), FakeConn([True, False])

    connects, sleeps = run_loop(make_settings(), [primary, deployment], max_sleeps=2)

    assert connects == [
        ("/tmp/replica.db", "libsql://example.turso.io", "secret-token"),
        ("/tmp/wcmktnorth2.db", NORTH_URL, "north-secret"),
    ]
    assert sleeps == [30, 30]  # one wait per round, not per market
    assert primary.checkpoints == deployment.checkpoints == 2
    assert "north-secret" not in caplog.text


def test_one_markets_errors_do_not_affect_the_other(monkeypatch, caplog):
    configure_deployment(monkeypatch)
    caplog.set_level(logging.INFO, logger="wcapi.sync")
    primary = FakeConn([True, True])
    broken, repaired = FakeConn([OSError("network down")]), FakeConn([True])

    connects, _ = run_loop(make_settings(), [primary, broken, repaired], max_sleeps=2)

    assert [path for path, _, _ in connects] == [
        "/tmp/replica.db",
        "/tmp/wcmktnorth2.db",
        "/tmp/wcmktnorth2.db",
    ]
    assert not primary.closed and primary.checkpoints == 2
    assert broken.closed and repaired.checkpoints == 1
    assert "pull failed market=deployment" in caplog.text


@pytest.mark.parametrize("missing", ["TURSO_WCMKTNORTH_URL", "TURSO_WCMKTNORTH_TOKEN"])
def test_market_without_turso_settings_is_skipped(monkeypatch, caplog, missing):
    configure_deployment(monkeypatch)
    monkeypatch.setenv(missing, "")

    connects, _ = run_loop(make_settings(), [FakeConn([True])], max_sleeps=1)

    assert [path for path, _, _ in connects] == ["/tmp/replica.db"]
    assert "not syncing market=deployment" in caplog.text and missing in caplog.text


def test_market_turso_settings_can_come_from_the_env_file(monkeypatch, tmp_path):
    env_file = tmp_path / "dev.env"
    env_file.write_text(f'TURSO_WCMKTNORTH_URL = "{NORTH_URL}"\nTURSO_WCMKTNORTH_TOKEN = "t"\n')
    monkeypatch.setitem(Settings.model_config, "env_file", str(env_file))

    [_, deployment] = sync_main.market_sources(make_settings())

    assert (deployment.url, deployment.token) == (NORTH_URL, "t")
    assert "token='t'" not in repr(deployment)


def test_admin_tool_recognizes_only_the_primary_markets_pull(monkeypatch, caplog):
    configure_deployment(monkeypatch)
    caplog.set_level(logging.INFO, logger="wcapi.sync")
    run_loop(make_settings(), [FakeConn([True]), FakeConn([True])], max_sleeps=1)
    pulls = [r.getMessage() for r in caplog.records if "pull ok" in r.getMessage()]
    assert len(pulls) == 2 and [PULL_OK in line for line in pulls] == [True, False]


def sde_settings(**overrides) -> Settings:
    values = {
        "sde_turso_url": "libsql://sde.turso.io",
        "sde_turso_auth_token": SecretStr("sde-secret"),
    }
    return make_settings(**(values | overrides))


def test_syncs_the_sde_database_after_the_markets(monkeypatch, caplog):
    configure_deployment(monkeypatch)
    caplog.set_level(logging.INFO, logger="wcapi.sync")
    conns = [FakeConn([True]), FakeConn([True]), sde := FakeConn([True])]

    connects, _ = run_loop(sde_settings(), conns, max_sleeps=1)

    assert connects[-1] == ("/tmp/sdelite2.db", "libsql://sde.turso.io", "sde-secret")
    assert len(connects) == 3 and sde.checkpoints == 1
    assert "pull ok database=sde" in caplog.text
    assert "sde-secret" not in caplog.text


def test_sde_errors_do_not_affect_the_markets(caplog):
    primary = FakeConn([True, True])
    broken, repaired = FakeConn([OSError("network down")]), FakeConn([True])

    run_loop(sde_settings(), [primary, broken, repaired], max_sleeps=2)

    assert not primary.closed and primary.checkpoints == 2
    assert broken.closed and repaired.checkpoints == 1
    assert "pull failed database=sde" in caplog.text


@pytest.mark.parametrize(
    "missing",
    [
        {"sde_turso_url": None},
        {"sde_turso_url": ""},
        {"sde_turso_auth_token": None},
        {"sde_turso_auth_token": SecretStr("")},
    ],
)
def test_sde_without_turso_settings_is_skipped(caplog, missing):
    connects, _ = run_loop(sde_settings(**missing), [FakeConn([True])], max_sleeps=1)

    assert [path for path, _, _ in connects] == ["/tmp/replica.db"]
    assert "not syncing database=sde" in caplog.text
