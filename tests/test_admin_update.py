import asyncio
from pathlib import Path

import pytest

from admin_util import settle, text_of
from wcapi.admin import app as app_module
from wcapi.admin.app import AdminApp
from wcapi.admin.backend import FETCH_UNIT, ROLLBACK_UNIT, UPDATE_UNIT, ServerError, UnitState
from wcapi.admin.screens.home import HomeScreen
from wcapi.admin.screens.setup import SetupScreen
from wcapi.admin.screens.update import UpdateScreen
from wcapi.admin.sim import Scenario, SimServer
from wcapi.admin.widgets import ConfirmDialog


async def open_update(pilot, mode: str = "offer") -> None:
    await settle(pilot)  # Home has fetched
    pilot.app.push_screen(UpdateScreen(mode))  # type: ignore[arg-type]
    await settle(pilot)


async def run_update(pilot) -> None:
    await pilot.click("#update-now")
    await pilot.pause()
    await pilot.click("#confirm-yes")
    await settle(pilot)


async def test_offer_lists_changes_and_service_file(tmp_path: Path):
    app = AdminApp(SimServer(tmp_path))
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        assert text_of(app, "#update-range").startswith("a81d251 → ")
        changes = text_of(app, "#update-changes")
        assert "2 changes on GitHub" in changes and "• feat: MCP server at /mcp" in changes
        assert "esi-api.service" in text_of(app, "#update-service-files")


async def test_good_update_finishes_all_steps_and_offers_reopen(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        await run_update(pilot)
        assert UPDATE_UNIT in sim.started
        assert all(line.startswith("✓") for line in text_of(app, "#steps").splitlines())
        assert text_of(app, "#result").startswith("Updated to ")
        assert app.screen.query_one("#reopen").display
        git = await sim.git()
        assert git.pending == ()


async def test_failed_step_offers_put_back_which_restores_the_version(tmp_path: Path):
    sim = SimServer(tmp_path, Scenario(fail_step="packages"))
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        await run_update(pilot)
        assert text_of(app, "#steps").splitlines()[1] == "✗ Install packages"
        assert "The update stopped at: Install packages." in text_of(app, "#result")
        await pilot.click("#put-back")
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert ROLLBACK_UNIT in sim.started
        assert text_of(app, "#result").startswith("Put back a81d251.")
        assert (await sim.git()).head.short == "a81d251"


async def test_failed_health_check_after_update_offers_put_back(tmp_path: Path):
    sim = SimServer(tmp_path, Scenario(api_down_after_update=True))
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        await run_update(pilot)
        assert text_of(app, "#steps").splitlines()[4].startswith("✗")
        assert app.screen.query_one("#put-back").display


async def test_dirty_checkout_blocks_the_update(tmp_path: Path):
    sim = SimServer(tmp_path)
    sim.dirty = True
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        assert app.screen.query_one("#update-now").disabled
        assert "local changes" in text_of(app, "#update-dirty")


async def test_commit_subject_with_markup_characters_is_shown_literally(tmp_path: Path):
    sim = SimServer(tmp_path)
    sim.pending_subjects = ["fix: handle [/] and [bold] in names"]
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        assert "• fix: handle [/] and [bold] in names" in text_of(app, "#update-changes")


async def test_manual_step_is_listed_but_does_not_block(tmp_path: Path):
    sim = SimServer(tmp_path)
    sim.extra_changed_paths = [("M", "deploy/Caddyfile")]
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        assert "deploy/Caddyfile" in text_of(app, "#update-manual")
        assert not app.screen.query_one("#update-now").disabled


async def test_watch_mode_attaches_to_a_running_update(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await settle(pilot)
        await sim.start(UPDATE_UNIT)
        await open_update(pilot, "watch")
        assert all(line.startswith("✓") for line in text_of(app, "#steps").splitlines())


# Beyond the brief's list.


async def test_offer_fits_80x24(tmp_path: Path):
    app = AdminApp(SimServer(tmp_path))
    async with app.run_test(size=(80, 24)) as pilot:
        await open_update(pilot)
        for selector in ("#update-range", "#update-changes", "#update-now", "#update-back"):
            region = app.screen.query_one(selector).region
            assert region.width and region.height, selector
            assert region.right <= 80 and region.bottom <= 24, selector
        region = app.screen.query_one("#steps").region
        assert region.width and region.height
        assert region.right <= 80 and region.bottom <= 24


async def test_up_to_date_offers_nothing_to_install(tmp_path: Path):
    app = AdminApp(SimServer(tmp_path, Scenario(pending=0)))
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        assert text_of(app, "#update-range") == "a81d251 · up to date"
        assert app.screen.query_one("#update-now").disabled
        assert not app.screen.query_one("#update-changes").display


async def test_confirmation_names_the_version_and_cancel_changes_nothing(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        await pilot.click("#update-now")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmDialog)
        assert text_of(app, "#confirm-text").startswith("Update to 4c2e9f0? The API will be")
        await pilot.click("#confirm-no")
        await settle(pilot)
        assert UPDATE_UNIT not in sim.started


async def test_tool_files_are_loaded_before_the_update_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    sim = SimServer(tmp_path)
    order: list[str] = []
    real_start = sim.start

    async def start(unit: str) -> None:
        order.append(unit)
        await real_start(unit)

    sim.start = start  # type: ignore[method-assign]
    monkeypatch.setattr(app_module, "preload", lambda: order.append("preload"))
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        await run_update(pilot)
        assert order[-2:] == ["preload", UPDATE_UNIT]


async def test_escape_and_buttons_do_nothing_while_an_update_runs(tmp_path: Path):
    sim = SimServer(tmp_path)
    release = asyncio.Event()
    real_start = sim.start

    async def slow_start(unit: str) -> None:
        if unit == UPDATE_UNIT:
            await release.wait()
        await real_start(unit)

    sim.start = slow_start  # type: ignore[method-assign]
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        fetches = sim.started.count(FETCH_UNIT)
        await pilot.click("#update-now")
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await pilot.pause()
        await pilot.press("escape")
        await pilot.click("#update-back")
        await pilot.click("#update-check")
        await pilot.pause()
        assert isinstance(app.screen, UpdateScreen)
        assert text_of(app, "#result") == "Updating…"
        assert app.screen.query_one("#update-back").disabled
        assert sim.started.count(FETCH_UNIT) == fetches
        release.set()
        await settle(pilot)
        assert text_of(app, "#result").startswith("Updated to 4c2e9f0.")
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, HomeScreen)


async def test_check_for_a_new_version_reports_a_failed_fetch(tmp_path: Path):
    sim = SimServer(tmp_path)
    real_unit = sim.unit

    async def unit(name: str) -> UnitState:
        state = await real_unit(name)
        if name == FETCH_UNIT and state.active_state != "activating":
            return UnitState("failed", "exit-code", state.active_since, state.finished_at)
        return state

    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        sim.unit = unit  # type: ignore[method-assign]
        await pilot.click("#update-check")
        await settle(pilot)
        assert text_of(app, "#result") == "Could not reach GitHub. Try again in a moment."
        assert not app.screen.query_one("#update-check").disabled
        assert not app.screen.query_one("#update-now").disabled


async def test_check_for_a_new_version_fetches_and_shows_the_changes(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        before = sim.started.count(FETCH_UNIT)
        await pilot.click("#update-check")
        await settle(pilot)
        assert sim.started.count(FETCH_UNIT) == before + 1
        assert "2 changes on GitHub" in text_of(app, "#update-changes")
        assert not app.screen.query_one("ResultPanel").display


async def test_a_unit_that_cannot_start_is_a_failed_result(tmp_path: Path):
    sim = SimServer(tmp_path)

    async def refuse(unit: str) -> None:
        raise ServerError("Unit wcapi-update.service not found.", "line one\nline two")

    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        sim.start = refuse  # type: ignore[method-assign]
        await run_update(pilot)
        assert text_of(app, "#result") == "Unit wcapi-update.service not found."
        assert app.screen.query_one("#result").has_class("failed")
        assert text_of(app, "#details-text") == "line one\nline two"
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, HomeScreen)


async def test_a_refused_update_leads_to_setup_incomplete(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        sim.scenario.not_permitted = True
        await run_update(pilot)
        assert isinstance(app.screen, SetupScreen)


async def test_show_details_shows_the_update_log(tmp_path: Path):
    app = AdminApp(SimServer(tmp_path))
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        assert not app.screen.query_one("#update-log").display
        await run_update(pilot)
        await pilot.click("#show-details")
        await pilot.pause()
        assert app.screen.query_one("#update-log").display
        assert "HEAD is now at 4c2e9f0" in text_of(app, "#update-log")


async def test_reopen_exits_with_reopen(tmp_path: Path):
    app = AdminApp(SimServer(tmp_path))
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        await run_update(pilot)
        await pilot.click("#reopen")
        await pilot.pause()
    assert app.return_value == "reopen"


async def test_rollback_mode_opens_on_the_put_back_confirmation(tmp_path: Path):
    sim = SimServer(tmp_path, Scenario(interrupted=True))
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot, "rollback")
        assert isinstance(app.screen, ConfirmDialog)
        assert text_of(app, "#confirm-text").startswith("Put back the previous version? ")
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert ROLLBACK_UNIT in sim.started
        assert text_of(app, "#result").startswith("Put back a81d251.")


async def test_home_entries_open_the_update_screen(tmp_path: Path):
    app = AdminApp(SimServer(tmp_path))
    async with app.run_test(size=(100, 34)) as pilot:
        await settle(pilot)
        home = app.screen
        assert isinstance(home, HomeScreen)
        for entry, mode in (("update", "offer"), ("notice-watch", "watch")):
            home.open_entry(entry)
            await settle(pilot)
            screen = app.screen
            assert isinstance(screen, UpdateScreen) and screen.mode == mode
            await pilot.press("escape")
            await pilot.pause()
