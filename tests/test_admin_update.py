import asyncio
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from textual.widgets import Button, OptionList

from admin_util import settle, text_of
from wcapi.admin import app as app_module
from wcapi.admin.app import AdminApp
from wcapi.admin.backend import (
    FETCH_UNIT,
    ROLLBACK_UNIT,
    SYNC_UNIT,
    UPDATE_UNIT,
    GitState,
    ServerError,
    UnitState,
)
from wcapi.admin.screens import update as update_module
from wcapi.admin.screens.home import HomeScreen
from wcapi.admin.screens.setup import SetupScreen
from wcapi.admin.screens.update import LOST, SLOW, UpdateScreen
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


async def test_a_failed_download_says_nothing_changed_and_offers_no_put_back(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        await run_update(pilot)  # a good update: there is a previous version from now on
        sim.push("feat: a third change")
        sim.scenario.fail_step = "download"
        await pilot.click("#update-check")
        await settle(pilot)
        await run_update(pilot)
        assert text_of(app, "#result") == (
            "The update stopped at: Download the new version. Nothing was changed."
        )
        assert not app.screen.query("#put-back") or not app.screen.query_one("#put-back").display
        assert (await sim.git()).has_previous
        await pilot.press("escape")
        await settle(pilot)
        assert isinstance(app.screen, HomeScreen)
        assert "The last update failed. Nothing was changed." in text_of(app, "#notices")
        menu = app.screen.query_one("#menu", OptionList)
        ids = [menu.get_option_at_index(i).id for i in range(menu.option_count)]
        assert "notice-rollback" not in ids


async def test_watching_a_failed_download_says_nothing_changed(tmp_path: Path):
    sim = SimServer(tmp_path)
    for fail_step in (None, "download"):  # a good update, then one that cannot download
        sim.scenario.fail_step = fail_step
        await sim.start(FETCH_UNIT)
        await sim.sleep(2)
        await sim.start(UPDATE_UNIT)
        await sim.sleep(30)
        sim.push("feat: a third change")
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot, "watch")
        assert text_of(app, "#result").endswith("Download the new version. Nothing was changed.")
        assert text_of(app, "#steps").splitlines()[:2] == [
            "✗ Download the new version",
            "· Install packages",
        ]
        assert not app.screen.query("#put-back") or not app.screen.query_one("#put-back").display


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


# Fix round 1.


async def test_watched_health_check_ignores_journal_lines_from_before_the_update(
    tmp_path: Path,
):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await settle(pilot)
        sim.log(SYNC_UNIT, "ERROR wcapi.sync: an old problem, fixed since", 3)
        await sim.sleep(60)
        await sim.start(UPDATE_UNIT)
        await open_update(pilot, "watch")
        assert app.screen.query_one("#result").has_class("ok"), text_of(app, "#result")


async def test_one_failed_status_read_does_not_end_the_watch(tmp_path: Path):
    sim = SimServer(tmp_path)
    real_unit = sim.unit
    calls = {"n": 0}

    async def flaky(name: str) -> UnitState:
        if name == UPDATE_UNIT and UPDATE_UNIT in sim.started:
            calls["n"] += 1
            if calls["n"] == 3:
                raise ServerError("The server did not answer.")
        return await real_unit(name)

    sim.unit = flaky  # type: ignore[method-assign]
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        await run_update(pilot)
        assert calls["n"] > 3
        assert text_of(app, "#result").startswith("Updated to 4c2e9f0.")


async def test_five_failed_status_reads_in_a_row_lose_track_without_a_failure(tmp_path: Path):
    sim = SimServer(tmp_path)
    real_unit = sim.unit

    async def down(name: str) -> UnitState:
        if name == UPDATE_UNIT and UPDATE_UNIT in sim.started:
            raise ServerError("The server did not answer.")
        return await real_unit(name)

    sim.unit = down  # type: ignore[method-assign]
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        await run_update(pilot)
        assert text_of(app, "#result") == LOST
        assert not app.screen.query_one("#result").has_class("failed")
        assert not app.screen.query("#put-back") or not app.screen.query_one("#put-back").display
        assert app.screen.query_one("#update-now").disabled
        assert not app.screen.query_one("#update-back").disabled
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, HomeScreen)


async def test_watch_shows_the_outcome_of_a_job_that_already_finished(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await settle(pilot)
        await sim.start(UPDATE_UNIT)
        await sim.sleep(30)
        await open_update(pilot, "watch")
        assert all(line.startswith("✓") for line in text_of(app, "#steps").splitlines())
        assert text_of(app, "#result").startswith("The update has finished.")
        assert app.screen.query_one("#reopen").display


async def test_watch_with_nothing_recent_shows_the_offer(tmp_path: Path):
    app = AdminApp(SimServer(tmp_path))
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot, "watch")
        assert not app.screen.query_one("ResultPanel").display
        assert not app.screen.query_one("#update-now").disabled


async def test_watch_of_an_interrupted_update_offers_put_back(tmp_path: Path):
    app = AdminApp(SimServer(tmp_path, Scenario(interrupted=True)))
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot, "watch")
        assert app.screen.query_one("#result").has_class("failed")
        assert app.screen.query_one("#put-back").display


async def test_an_update_that_never_ends_stops_watching_after_twenty_minutes(tmp_path: Path):
    sim = SimServer(tmp_path)
    real_unit = sim.unit

    async def stuck(name: str) -> UnitState:
        state = await real_unit(name)
        if name == UPDATE_UNIT and UPDATE_UNIT in sim.started:
            return UnitState("activating", "success", None, None)
        return state

    sim.unit = stuck  # type: ignore[method-assign]
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        start = sim.now()
        await run_update(pilot)
        assert text_of(app, "#result") == SLOW
        assert sim.now() - start >= timedelta(minutes=20)
        assert sim.now() - start < timedelta(minutes=21)
        assert app.screen.query_one("#update-now").disabled
        assert not app.screen.query_one("#update-back").disabled


async def test_put_back_offers_reopen(tmp_path: Path):
    sim = SimServer(tmp_path, Scenario(interrupted=True))
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot, "rollback")
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert text_of(app, "#result").startswith("Put back a81d251.")
        assert app.screen.query_one("#reopen").display


async def test_watched_running_update_offers_reopen(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await settle(pilot)
        await sim.start(UPDATE_UNIT)
        await open_update(pilot, "watch")
        assert app.screen.query_one("#result").has_class("ok")
        assert app.screen.query_one("#reopen").display


async def test_update_without_tool_changes_does_not_offer_reopen(tmp_path: Path):
    sim = SimServer(tmp_path)
    real_git = sim.git

    async def git() -> GitState:
        state = await real_git()
        paths = tuple(p for p in state.changed_paths if not p[1].startswith("src/wcapi/admin/"))
        return replace(state, changed_paths=paths)

    sim.git = git  # type: ignore[method-assign]
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        await run_update(pilot)
        assert text_of(app, "#result").startswith("Updated to 4c2e9f0.")
        assert not app.screen.query_one("#reopen").display


async def test_log_view_reads_at_most_200_lines(tmp_path: Path):
    sim = SimServer(tmp_path)
    limits: list[int] = []
    real_journal = sim.journal

    async def journal(units, *, since=None, after=None, limit=500):
        if UPDATE_UNIT in units:
            limits.append(limit)
        return await real_journal(units, since=since, after=after, limit=limit)

    sim.journal = journal  # type: ignore[method-assign]
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        await run_update(pilot)  # offer mode
        await pilot.press("escape")
        await sim.sleep(60)
        await open_update(pilot, "watch")  # a job that already finished
    assert limits and set(limits) == {200}


async def test_success_stays_when_the_last_git_read_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    sim = SimServer(tmp_path)
    real_git = sim.git
    fail = {"on": False}

    async def git() -> GitState:
        if fail["on"]:
            raise ServerError("The server did not answer.")
        return await real_git()

    real_check = update_module.check_units

    async def check(server, units, *, since):
        result = await real_check(server, units, since=since)
        fail["on"] = True
        return result

    sim.git = git  # type: ignore[method-assign]
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        monkeypatch.setattr(update_module, "check_units", check)
        await run_update(pilot)
        assert text_of(app, "#result").startswith("Updated to 4c2e9f0.")
        assert app.screen.query_one("#result").has_class("ok")
        assert app.screen.query_one("#update-now").disabled


async def test_notice_rollback_from_home_opens_on_the_put_back_confirmation(tmp_path: Path):
    app = AdminApp(SimServer(tmp_path, Scenario(interrupted=True)))
    async with app.run_test(size=(100, 34)) as pilot:
        await settle(pilot)
        # The notice adds "Put back previous version" above "Update", which keeps the cursor.
        await pilot.press("up", "enter")
        await settle(pilot)
        assert isinstance(app.screen, ConfirmDialog)
        assert isinstance(app.screen_stack[-2], UpdateScreen)
        assert app.screen_stack[-2].mode == "rollback"  # type: ignore[attr-defined]


async def test_failed_apply_offers_put_back(tmp_path: Path):
    sim = SimServer(tmp_path, Scenario(fail_step="apply"))
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        await run_update(pilot)
        steps = text_of(app, "#steps").splitlines()
        assert steps[2].startswith("✗") or steps[3].startswith("✗")
        assert "The update stopped at: " in text_of(app, "#result")
        assert app.screen.query_one("#put-back").display


# Final review: a standing put-back.


async def test_put_back_is_always_offered_while_there_is_a_previous_version(tmp_path: Path):
    # The health check passed, but the owner judges the new version bad.
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        assert not app.screen.query_one("#update-put-back").display  # nothing to put back yet
        await run_update(pilot)
        assert text_of(app, "#result").startswith("Updated to 4c2e9f0.")
        button = app.screen.query_one("#update-put-back", Button)
        assert button.display and not button.disabled
        await pilot.click("#update-put-back")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmDialog)
        assert app.screen.focused is app.screen.query_one("#confirm-no")
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert ROLLBACK_UNIT in sim.started
        assert text_of(app, "#result").startswith("Put back a81d251.")
        assert not app.screen.query_one("#update-put-back").display  # previous == HEAD now


async def test_put_back_survives_a_check_after_a_failed_health_check(tmp_path: Path):
    sim = SimServer(tmp_path, Scenario(api_down_after_update=True))
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        await run_update(pilot)
        await pilot.click("#update-check")  # clears the result and its put-back
        await settle(pilot)
        assert not app.screen.query_one("ResultPanel").display
        assert app.screen.query_one("#update-put-back").display
        await pilot.press("escape")
        await settle(pilot)
        home = app.screen
        assert isinstance(home, HomeScreen)
        home._refresh_soon()  # the second refresh in a row without an answer
        await settle(pilot)
        assert "The API is not answering." in text_of(app, "#notices")
        menu = app.screen.query_one("#menu", OptionList)
        assert menu.get_option_at_index(0).id == "notice-rollback"
        await pilot.press("up", "enter")
        await settle(pilot)
        assert isinstance(app.screen, ConfirmDialog)
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert text_of(app, "#result").startswith("Put back a81d251.")


async def test_put_back_is_disabled_while_an_update_runs(tmp_path: Path):
    sim = SimServer(tmp_path, Scenario(interrupted=True))
    sim.push("feat: a third change")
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
        assert not app.screen.query_one("#update-put-back", Button).disabled
        await pilot.click("#update-now")
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await pilot.pause()
        assert app.screen.query_one("#update-put-back", Button).disabled
        await pilot.click("#update-put-back")
        await pilot.pause()
        assert isinstance(app.screen, UpdateScreen)  # no dialog
        release.set()
        await settle(pilot)


async def test_offer_with_a_previous_version_fits_80x24(tmp_path: Path):
    sim = SimServer(tmp_path, Scenario(interrupted=True))
    sim.push("feat: a third change")
    app = AdminApp(sim)
    async with app.run_test(size=(80, 24)) as pilot:
        await open_update(pilot)
        for selector in ("#update-now", "#update-back", "#steps", "#update-put-back"):
            region = app.screen.query_one(selector).region
            assert region.width and region.height, selector
            assert region.right <= 80 and region.bottom <= 24, selector
