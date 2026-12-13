from pathlib import Path

import pytest

from wcapi import envfile, tokens
from wcapi.admin import health
from wcapi.admin.backend import API_UNIT, SYNC_UNIT, NotPermitted, UnitState
from wcapi.admin.sim import Scenario, SimServer


async def test_restart_api_checks_only_the_api(tmp_path: Path):
    sim = SimServer(tmp_path)
    start = sim.now()
    result = await health.restart_and_check(sim, [API_UNIT])
    assert result.ok and result.summary == "The API is running and answering."
    assert sim.restarts == [(API_UNIT,)]
    assert (sim.now() - start).total_seconds() < 10  # did not wait for a data pull


async def test_restart_both_waits_for_pull(tmp_path: Path):
    result = await health.restart_and_check(SimServer(tmp_path), [SYNC_UNIT, API_UNIT])
    assert result.ok
    assert result.summary == (
        "The API is running and answering. The data sync is running and pulled successfully."
    )


async def test_api_that_never_answers_fails_with_details(tmp_path: Path):
    sim = SimServer(tmp_path, Scenario(api_down_after_env_change=True))
    _, result = await health.apply_and_check(
        sim, [sim.api_env], [API_UNIT], lambda: tokens.add(sim.api_env, "carol", [])
    )
    assert not result.ok
    assert result.summary == "The API stopped right after starting."
    assert result.details


async def test_failed_change_keeps_the_old_backup_and_put_back_restores_it(tmp_path: Path):
    sim = SimServer(tmp_path, Scenario(api_down_after_env_change=True))
    original = sim.api_env.read_text()
    await health.apply_and_check(
        sim, [sim.api_env], [API_UNIT], lambda: tokens.add(sim.api_env, "carol", [])
    )
    assert envfile.backup_path(sim.api_env).read_text() == original
    result = await health.put_back(sim, [sim.api_env], [API_UNIT])
    assert result.ok and sim.api_env.read_text() == original


async def test_successful_change_refreshes_the_backup(tmp_path: Path):
    sim = SimServer(tmp_path)
    token, result = await health.apply_and_check(
        sim, [sim.api_env], [API_UNIT], lambda: tokens.add(sim.api_env, "carol", [])
    )
    assert result.ok and len(token) > 20
    assert envfile.backup_path(sim.api_env).read_text() == sim.api_env.read_text()


async def test_not_permitted_propagates(tmp_path: Path):
    sim = SimServer(tmp_path, Scenario(not_permitted=True))
    with pytest.raises(NotPermitted):
        await health.restart_and_check(sim, [API_UNIT])


async def test_refused_restart_leaves_the_file_as_it_was(tmp_path: Path):
    sim = SimServer(tmp_path, Scenario(not_permitted=True))
    before = sim.api_env.read_bytes()
    with pytest.raises(NotPermitted):
        await health.apply_and_check(
            sim, [sim.api_env], [API_UNIT], lambda: tokens.add(sim.api_env, "carol", [])
        )
    assert sim.api_env.read_bytes() == before


async def test_backup_follows_an_out_of_band_change_while_healthy(tmp_path: Path):
    sim = SimServer(tmp_path)
    envfile.ensure_backup(sim.api_env)  # left by an earlier change
    tokens.revoke(sim.api_env, "alice-frontend")  # another terminal, then a manual restart
    after_revoke = sim.api_env.read_text()

    def failing_change() -> str:
        sim.scenario.api_down_after_env_change = True  # the API breaks on this change
        return tokens.add(sim.api_env, "carol", [])

    _, result = await health.apply_and_check(sim, [sim.api_env], [API_UNIT], failing_change)
    assert not result.ok
    await health.put_back(sim, [sim.api_env], [API_UNIT])
    assert sim.api_env.read_text() == after_revoke
    assert "alice-frontend" not in sim.api_env.read_text()


async def test_two_failed_changes_in_a_row_put_back_the_original(tmp_path: Path):
    sim = SimServer(tmp_path, Scenario(api_down_after_env_change=True))
    original = sim.api_env.read_text()
    for name in ("carol", "dave"):
        _, result = await health.apply_and_check(
            sim, [sim.api_env], [API_UNIT], lambda name=name: tokens.add(sim.api_env, name, [])
        )
        assert not result.ok
    await health.put_back(sim, [sim.api_env], [API_UNIT])
    assert sim.api_env.read_text() == original


async def test_healthy_now_looks_once_without_waiting(tmp_path: Path):
    sim = SimServer(tmp_path)
    start = sim.now()
    assert await health.healthy_now(sim, [API_UNIT, SYNC_UNIT])
    assert sim.now() == start
    sim.scenario.api_down_after_env_change = True
    envfile.ensure_backup(sim.api_env)
    tokens.revoke(sim.api_env, "alice-frontend")
    assert not await health.healthy_now(sim, [API_UNIT])


def set_credential(sim: SimServer, value: str) -> None:
    lines = envfile.read_lines(sim.sync_env)
    envfile.write_lines(sim.sync_env, envfile.set_value(lines, "WCAPI_TURSO_AUTH_TOKEN", value))


async def test_two_failed_sync_saves_in_a_row_put_back_the_original(tmp_path: Path):
    # A wrong credential leaves the data sync active, logging failed pulls. That must not count
    # as healthy, or the second attempt would make the first wrong credential the backup.
    sim = SimServer(tmp_path, Scenario(sync_down_after_env_change=True))
    original = sim.sync_env.read_text()
    for value in ("wrong-1", "wrong-2"):
        _, result = await health.apply_and_check(
            sim, [sim.sync_env], [SYNC_UNIT], lambda value=value: set_credential(sim, value)
        )
        assert not result.ok and result.summary == "The data sync reported an error."
        assert "pull failed" in "\n".join(result.details)
        assert (await sim.unit(SYNC_UNIT)).active_state == "active"
    result = await health.put_back(sim, [sim.sync_env], [SYNC_UNIT])
    assert result.ok and sim.sync_env.read_text() == original


async def test_healthy_now_needs_a_pull_since_the_sync_started(tmp_path: Path):
    sim = SimServer(tmp_path)
    assert await health.healthy_now(sim, [SYNC_UNIT])
    await sim.restart([SYNC_UNIT])  # active again; its first pull is a few seconds away
    assert (await sim.unit(SYNC_UNIT)).active_state == "active"
    assert not await health.healthy_now(sim, [SYNC_UNIT])
    await sim.sleep(5)
    assert await health.healthy_now(sim, [SYNC_UNIT])


async def test_check_sync_fails_when_the_sync_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    sim = SimServer(tmp_path)

    async def stopped(name: str) -> UnitState:
        return UnitState("failed", "exit-code", None, sim.now())

    monkeypatch.setattr(sim, "unit", stopped)
    result = await health.check_sync(sim, since=sim.now())
    assert not result.ok and result.summary == "The data sync stopped right after starting."


async def test_check_sync_gives_up_after_90_seconds_without_a_pull(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    sim = SimServer(tmp_path)
    monkeypatch.setattr(sim, "_schedule_pull", lambda *args: None)  # pulls never happen
    start = sim.now()
    result = await health.restart_and_check(sim, [SYNC_UNIT])
    assert not result.ok
    assert result.summary == "The data sync has not pulled successfully within 90 seconds."
    assert (sim.now() - start).total_seconds() >= 90
    assert any("Started wcapi-sync.service" in line for line in result.details)
