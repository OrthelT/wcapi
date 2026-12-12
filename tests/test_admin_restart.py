import asyncio
from pathlib import Path

from textual.widgets import Button

from admin_util import settle, text_of
from wcapi.admin.app import AdminApp
from wcapi.admin.backend import API_UNIT, SYNC_UNIT, ServerError
from wcapi.admin.health import HealthResult
from wcapi.admin.screens.home import HomeScreen
from wcapi.admin.screens.restart import RestartScreen
from wcapi.admin.screens.setup import SetupScreen
from wcapi.admin.sim import SimServer
from wcapi.admin.widgets import ConfirmDialog, ResultPanel, StepList


async def open_restart(pilot) -> None:
    await settle(pilot)
    pilot.app.push_screen(RestartScreen())
    await pilot.pause()


async def test_restart_api_asks_first_with_cancel_focused(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test() as pilot:
        await open_restart(pilot)
        await pilot.press("enter")  # first choice: API
        await pilot.pause()
        assert isinstance(app.screen, ConfirmDialog)
        assert "unavailable for about 2 seconds" in text_of(app, "#confirm-text")
        assert app.focused is not None and app.focused.id == "confirm-no"
        await pilot.press("enter")  # Cancel
        await settle(pilot)
        assert sim.restarts == []


async def test_restart_both_reports_health(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test() as pilot:
        await open_restart(pilot)
        await pilot.press("down", "down", "enter")
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert sim.restarts == [(SYNC_UNIT, API_UNIT)]
        assert "The API is running and answering." in text_of(app, "#result")
        assert app.screen.query_one("#result").has_class("ok")


async def test_refused_restart_leads_to_setup_incomplete(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test() as pilot:
        await open_restart(pilot)
        sim.scenario.not_permitted = True
        await pilot.press("enter")
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert isinstance(app.screen, SetupScreen)


async def test_step_list_symbols(tmp_path: Path):
    app = AdminApp(SimServer(tmp_path))
    async with app.run_test() as pilot:
        await settle(pilot)
        steps = StepList(["One", "Two", "Three", "Four"], id="steps")
        await app.screen.mount(steps)
        steps.set_states(["done", "running", "waiting", "failed"])
        await pilot.pause()
        assert text_of(app, "#steps").splitlines() == ["✓ One", "◐ Two", "· Three", "✗ Four"]


async def test_server_error_is_a_failed_result_with_details(tmp_path: Path):
    sim = SimServer(tmp_path)

    async def refuse(units):
        raise ServerError("Could not restart the API.", "line one\nline two")

    sim.restart = refuse  # type: ignore[method-assign]
    app = AdminApp(sim)
    async with app.run_test() as pilot:
        await open_restart(pilot)
        await pilot.press("enter")
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert isinstance(app.screen, RestartScreen)
        assert text_of(app, "#result") == "Could not restart the API."
        assert app.screen.query_one("#result").has_class("failed")
        assert text_of(app, "#details-text") == "line one\nline two"


async def test_escape_cancels_the_dialog(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test() as pilot:
        await open_restart(pilot)
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("escape")
        await settle(pilot)
        assert isinstance(app.screen, RestartScreen)
        assert sim.restarts == []


async def test_result_panel_buttons_bubble_to_the_screen(tmp_path: Path):
    pressed: list[str | None] = []

    class Probe(RestartScreen):
        def on_button_pressed(self, event: Button.Pressed) -> None:
            pressed.append(event.button.id)

    app = AdminApp(SimServer(tmp_path))
    async with app.run_test() as pilot:
        await settle(pilot)
        app.push_screen(Probe())
        await pilot.pause()
        panel = app.screen.query_one(ResultPanel)
        action = ("put-back", "Put back previous settings")
        panel.show(HealthResult(False, "It failed."), actions=[action])
        await pilot.pause()
        await pilot.click("#put-back")
        await pilot.pause()
        assert pressed == ["put-back"]
        panel.show(HealthResult(True, "Fine."))
        await pilot.pause()
        assert not app.screen.query_one("#put-back").display
        assert not app.screen.query_one("#details").display


async def test_home_menu_opens_restart(tmp_path: Path):
    app = AdminApp(SimServer(tmp_path))
    async with app.run_test() as pilot:
        await settle(pilot)
        await pilot.press("down", "enter")
        await pilot.pause()
        assert isinstance(app.screen, RestartScreen)


async def test_escape_does_nothing_while_a_restart_runs(tmp_path: Path):
    sim = SimServer(tmp_path)
    release = asyncio.Event()
    real_restart = sim.restart

    async def slow_restart(units):
        await release.wait()
        await real_restart(units)

    sim.restart = slow_restart  # type: ignore[method-assign]
    app = AdminApp(sim)
    async with app.run_test() as pilot:
        await settle(pilot)
        await pilot.press("down", "enter")  # Home -> Restart
        await pilot.pause()
        await pilot.press("enter")  # API
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, RestartScreen)
        assert text_of(app, "#result") == "Restarting…"
        release.set()
        await settle(pilot)
        assert "The API is running and answering." in text_of(app, "#result")
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, HomeScreen)
