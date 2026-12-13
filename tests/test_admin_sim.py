from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from wcapi import tokens
from wcapi.admin.backend import (
    API_UNIT,
    APPLY_UNIT,
    FETCH_UNIT,
    ROLLBACK_UNIT,
    SYNC_UNIT,
    UPDATE_UNIT,
    LogLine,
    NotPermitted,
    Preflight,
    is_error,
)
from wcapi.admin.sim import SCENARIOS, Scenario, SimServer


def line(message: str, priority: int = 6) -> LogLine:
    return LogLine(datetime(2026, 12, 11, tzinfo=UTC), API_UNIT, message, priority, "c")


def test_is_error():
    assert is_error(line("x", priority=3))
    assert is_error(line("2026-12-11 ERROR wcapi.sync: pull failed"))
    assert is_error(line("Traceback (most recent call last):"))
    assert not is_error(line("INFO wcapi.sync: pull ok changed=False in 0.4s"))
    assert not is_error(line("GET /api/market/errors 200"))


def test_preflight_problem_order():
    ok = Preflight(True, True, True, True, True)
    assert ok.problem is None
    assert Preflight(False, True, True, True, False).problem == (
        "Disconnect and reconnect to finish setup."
    )
    assert "wcapi-admin group" in (Preflight(False, True, True, False, False).problem or "")
    assert "/etc/wcapi" in (Preflight(False, True, True, True, True).problem or "")


async def test_sim_starts_healthy_with_three_tokens(tmp_path: Path):
    sim = SimServer(tmp_path)
    assert (await sim.unit(API_UNIT)).active_state == "active"
    assert await sim.api_status() == 401
    assert [u.username for u in tokens.users(sim.api_env)] == [
        "alice-frontend",
        "bob-sheets",
        "status-page",
    ]
    assert (await sim.git()).pending == ()


async def test_fetch_reveals_pending_changes(tmp_path: Path):
    sim = SimServer(tmp_path)
    await sim.start(FETCH_UNIT)
    assert (await sim.unit(FETCH_UNIT)).active_state == "activating"
    await sim.sleep(2)
    git = await sim.git()
    assert [c.subject for c in git.pending] == [
        "feat: MCP server at /mcp",
        "fix: strip whitespace from sync token",
    ]
    assert ("M", "deploy/esi-api.service") in git.changed_paths


async def test_update_runs_apply_and_restarts_services(tmp_path: Path):
    sim = SimServer(tmp_path)
    await sim.start(FETCH_UNIT)
    await sim.sleep(2)
    before = (await sim.unit(API_UNIT)).active_since
    target = (await sim.git()).remote
    await sim.start(UPDATE_UNIT)
    await sim.sleep(11)
    assert (await sim.unit(UPDATE_UNIT)).result == "success"
    assert (await sim.unit(APPLY_UNIT)).active_state == "activating"
    await sim.sleep(3)
    git = await sim.git()
    assert git.head == target and git.has_previous
    after = (await sim.unit(API_UNIT)).active_since
    assert before and after and after > before


async def test_one_shot_units_never_set_active_since(tmp_path: Path):
    # Like systemd: a Type=oneshot unit has no ActiveEnterTimestamp, only InactiveEnterTimestamp.
    one_shots = (FETCH_UNIT, UPDATE_UNIT, ROLLBACK_UNIT, APPLY_UNIT)
    sim = SimServer(tmp_path)
    await sim.start(FETCH_UNIT)
    assert (await sim.unit(FETCH_UNIT)).active_since is None
    await sim.sleep(2)
    await sim.start(UPDATE_UNIT)
    await sim.sleep(12)
    assert (await sim.unit(APPLY_UNIT)).active_state == "activating"
    assert (await sim.unit(APPLY_UNIT)).active_since is None
    await sim.sleep(5)
    await sim.start(ROLLBACK_UNIT)
    await sim.sleep(30)
    for unit in one_shots:
        state = await sim.unit(unit)
        assert state.active_since is None, unit
        assert state.finished_at is not None, unit
    failed = SimServer(tmp_path / "failed", Scenario(fail_step="download"))
    await failed.start(FETCH_UNIT)
    await failed.sleep(2)
    await failed.start(UPDATE_UNIT)
    await failed.sleep(5)
    state = await failed.unit(UPDATE_UNIT)
    assert (state.active_state, state.result, state.active_since) == ("failed", "exit-code", None)
    interrupted = SimServer(tmp_path / "interrupted", SCENARIOS["interrupted"])
    assert (await interrupted.unit(UPDATE_UNIT)).active_since is None


async def test_failed_packages_step_leaves_apply_untouched(tmp_path: Path):
    sim = SimServer(tmp_path, Scenario(fail_step="packages"))
    await sim.start(FETCH_UNIT)
    await sim.sleep(2)
    await sim.start(UPDATE_UNIT)
    await sim.sleep(30)
    assert (await sim.unit(UPDATE_UNIT)).active_state == "failed"
    assert (await sim.unit(APPLY_UNIT)).finished_at is None


async def test_restart_then_sync_logs_pull_ok(tmp_path: Path):
    sim = SimServer(tmp_path)
    since = sim.now()
    await sim.restart([SYNC_UNIT])
    await sim.sleep(4)
    assert sim.restarts == [(SYNC_UNIT,)]
    assert any("pull ok" in ln.message for ln in await sim.journal([SYNC_UNIT], since=since))
    assert (await sim.last_line(SYNC_UNIT, "pull ok")) is not None


async def test_not_permitted_scenario(tmp_path: Path):
    sim = SimServer(tmp_path, SCENARIOS["setup-incomplete"])
    with pytest.raises(NotPermitted):
        await sim.restart([API_UNIT])


async def test_sleep_is_instant_unless_realtime(tmp_path: Path):
    sim = SimServer(tmp_path)
    start = sim.now()
    await sim.sleep(3600)
    assert sim.now() - start == timedelta(hours=1)


async def test_realtime_catch_up_keeps_event_times_and_order(tmp_path: Path):
    sim = SimServer(tmp_path, realtime=True)
    t0 = sim.now()
    await sim.start(UPDATE_UNIT)
    sim._wall_origin -= 600  # the wall clock moves on 10 minutes before anyone looks
    sim.now()
    # download 3 s + packages 8 s, then wcapi-apply 3 s, then the services start
    assert (await sim.unit(UPDATE_UNIT)).finished_at == t0 + timedelta(seconds=11)
    assert (await sim.unit(APPLY_UNIT)).finished_at == t0 + timedelta(seconds=14)
    assert (await sim.unit(API_UNIT)).active_since == t0 + timedelta(seconds=14)
    times = [line.at for line in await sim.journal([UPDATE_UNIT, APPLY_UNIT, API_UNIT, SYNC_UNIT])]
    assert times == sorted(times)


async def test_a_failed_download_leaves_the_previous_version_where_it_was(tmp_path: Path):
    sim = SimServer(tmp_path)
    await sim.start(FETCH_UNIT)
    await sim.sleep(2)
    await sim.start(UPDATE_UNIT)
    await sim.sleep(30)  # a good update: the previous version is the one before it
    installed = (await sim.git()).head
    sim.push("feat: a third change")
    await sim.start(FETCH_UNIT)
    await sim.sleep(2)
    sim.scenario.fail_step = "download"
    await sim.start(UPDATE_UNIT)
    await sim.sleep(30)
    assert (await sim.unit(UPDATE_UNIT)).active_state == "failed"
    git = await sim.git()
    assert git.head == installed and [c.subject for c in git.pending] == ["feat: a third change"]
    assert git.has_previous  # still the version before the good update, not HEAD


async def test_journal_errors_only_picks_errors_before_the_limit(tmp_path: Path):
    sim = SimServer(tmp_path)
    sim.log(API_UNIT, "ERROR:    early")
    for i in range(10):
        sim.log(API_UNIT, f"INFO:     line {i}")
    assert [ln.message for ln in await sim.journal([API_UNIT], limit=3, errors_only=True)] == [
        "ERROR:    early"
    ]
