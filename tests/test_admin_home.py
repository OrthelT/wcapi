import asyncio
import os
import tempfile
from pathlib import Path

import pytest
from textual.screen import ModalScreen
from textual.widgets import OptionList, Static
from textual.worker import WorkerState

from admin_util import settle, text_of
from wcapi import envfile
from wcapi.admin.app import AdminApp, TooSmallScreen, crash_report, main, preload
from wcapi.admin.backend import API_UNIT, ServerError, UnitState
from wcapi.admin.screens.home import HomeScreen
from wcapi.admin.screens.setup import SetupScreen
from wcapi.admin.sim import SCENARIOS, Scenario, SimServer


async def test_home_shows_status_version_and_pending_changes(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(pilot)
        assert isinstance(app.screen, HomeScreen)
        assert app.theme == "ansi-dark"
        assert "running" in text_of(app, "#api-status")
        assert "up 3h 12m" in text_of(app, "#api-status")
        assert "last pull 2 min ago" in text_of(app, "#sync-status")
        assert text_of(app, "#version").startswith("a81d251")
        assert "2 changes on GitHub" in text_of(app, "#version-check")
        assert "2 changes are ready to install" in text_of(app, "#notices")
        assert sim.started == ["wcapi-fetch.service"]


async def test_home_fits_80x24_and_survives_a_small_window(tmp_path: Path):
    app = AdminApp(SimServer(tmp_path))
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(pilot)
        menu = app.screen.query_one("#menu")
        assert menu.region.bottom <= 23 and menu.region.height >= 5  # all five entries visible
        await pilot.resize_terminal(50, 12)
        await pilot.pause()
        assert text_of(app, "#too-small") == "Make this window larger."
        await pilot.resize_terminal(80, 24)
        await pilot.pause()
        assert not app.screen.query("#too-small")


@pytest.mark.parametrize(
    ("scenario", "expected"),
    [
        (Scenario(stale_session=True), "Disconnect and reconnect to finish setup."),
        (Scenario(missing="settings"), "/etc/wcapi"),
        (Scenario(not_permitted=True), "may not manage the services"),
    ],
)
async def test_setup_problems_show_the_setup_screen(tmp_path: Path, scenario, expected):
    app = AdminApp(SimServer(tmp_path, scenario))
    async with app.run_test() as pilot:
        await settle(pilot)
        assert isinstance(app.screen, SetupScreen)
        assert expected in text_of(app, "#setup-message")


async def test_stale_sync_and_interrupted_update_notices(tmp_path: Path):
    app = AdminApp(SimServer(tmp_path, SCENARIOS["sync-stale"]))
    async with app.run_test() as pilot:
        await settle(pilot)
        assert "has not pulled successfully for 23 minutes" in text_of(app, "#notices")
    app = AdminApp(SimServer(tmp_path / "b", SCENARIOS["interrupted"]))
    async with app.run_test() as pilot:
        await settle(pilot)
        assert "The last update did not finish." in text_of(app, "#notices")
        menu = app.screen.query_one("#menu", OptionList)
        assert menu.get_option_at_index(0).id == "notice-rollback"


def test_crash_report_and_preload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    path = crash_report("Traceback: boom")
    assert path == tmp_path / ".cache/wcapi-admin/last-error.txt"
    assert path.read_text() == "Traceback: boom"
    preload()
    import sys

    assert "wcapi.admin.screens.home" in sys.modules


def test_main_rejects_an_unknown_scenario(capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit):
        main(["--scenario", "nope"])


def test_preload_prints_nothing(capsys: pytest.CaptureFixture[str]):
    import sys

    preload()
    assert capsys.readouterr() == ("", "")
    assert "textual._sleep" not in sys.modules  # it runs a timing benchmark when imported


def test_a_crash_is_saved_not_printed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setenv("HOME", str(tmp_path))

    async def boom(self: HomeScreen) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(HomeScreen, "_refresh", boom)
    app = AdminApp(SimServer(tmp_path / "sim"))
    app.run(headless=True, size=(80, 24))
    assert app.return_code == 1
    assert app.crash_path is not None and "RuntimeError: boom" in app.crash_path.read_text()
    assert "Traceback" not in capsys.readouterr().err


async def test_a_failed_status_request_keeps_home_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(pilot)

        async def refused(name: str) -> UnitState:
            raise ServerError("The server refused the request.", "boom")

        monkeypatch.setattr(sim, "unit", refused)
        await pilot.press("r")
        await settle(pilot)
        assert isinstance(app.screen, HomeScreen)
        assert "The server did not answer. Press r to try again." in text_of(app, "#notices")
        assert "boom" not in text_of(app, "#notices")
        assert "running" in text_of(app, "#api-status")  # the last known state stays

        monkeypatch.undo()
        await pilot.press("r")
        await settle(pilot)
        assert "The server did not answer" not in text_of(app, "#notices")


@pytest.mark.parametrize(
    ("env", "line"),
    [
        ("sync_env", "WCAPI_SYNC_INTERVAL_MINUTES=abc"),
        ("api_env", "WCAPI_CORS_ALLOW_ORIGINS=not-json"),
    ],
)
async def test_a_bad_setting_keeps_home_open(tmp_path: Path, env: str, line: str):
    sim = SimServer(tmp_path, SCENARIOS["sync-stale"])
    path: Path = getattr(sim, env)
    key, _, value = line.partition("=")
    envfile.write_lines(path, envfile.set_value(envfile.read_lines(path), key, value))
    app = AdminApp(sim)
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(pilot)
        assert isinstance(app.screen, HomeScreen)
        notices = text_of(app, "#notices")
        assert "A setting could not be read. Open Settings to fix it." in notices
        # the default 5-minute interval still drives the stale-sync rule
        assert "has not pulled successfully for 23 minutes" in notices


async def test_a_tick_never_cancels_a_running_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(pilot)
        home = app.screen
        assert isinstance(home, HomeScreen)
        gate = asyncio.Event()
        unit = sim.unit

        async def slow(name: str) -> UnitState:
            await gate.wait()
            return await unit(name)

        monkeypatch.setattr(sim, "unit", slow)
        home._tick()
        await pilot.pause()
        first = [w for w in app.workers if w.group == "refresh"]
        assert len(first) == 1 and first[0].state == WorkerState.RUNNING
        home._tick()  # the first refresh is still waiting on the gate
        await pilot.pause()
        gate.set()
        await settle(pilot)
        assert first[0].state == WorkerState.SUCCESS


class Dialog(ModalScreen[None]):
    def compose(self):
        yield Static("dialog")


async def test_the_size_guard_works_under_a_dialog(tmp_path: Path):
    app = AdminApp(SimServer(tmp_path))
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(pilot)
        dialog = Dialog()
        app.push_screen(dialog)  # a dialog open before the window shrinks
        await pilot.pause()
        await pilot.resize_terminal(50, 12)
        await pilot.pause()
        assert isinstance(app.screen, TooSmallScreen)
        await pilot.resize_terminal(80, 24)
        await pilot.pause()
        assert app.screen is dialog
        assert not any(isinstance(s, TooSmallScreen) for s in app.screen_stack)

        app.pop_screen()
        await pilot.resize_terminal(50, 12)
        await pilot.pause()
        dialog = Dialog()
        app.push_screen(dialog)  # a dialog opened while the window is too small
        await pilot.pause()
        await pilot.resize_terminal(50, 13)
        await pilot.pause()
        assert isinstance(app.screen, TooSmallScreen)  # shown on top, once
        assert sum(isinstance(s, TooSmallScreen) for s in app.screen_stack) == 1
        await pilot.resize_terminal(80, 24)
        await pilot.pause()
        assert app.screen is dialog
        assert not any(isinstance(s, TooSmallScreen) for s in app.screen_stack)


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write a read-only directory")
def test_crash_report_falls_back_to_the_temp_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    home = tmp_path / "home"
    home.mkdir()
    home.chmod(0o500)
    monkeypatch.setenv("HOME", str(home))
    try:
        path = crash_report("Traceback: boom")
        assert path.parent == Path(tempfile.gettempdir())
        assert path.read_text() == "Traceback: boom"
        path.unlink()
    finally:
        home.chmod(0o700)


def menu_ids(app: AdminApp) -> list[str | None]:
    menu = app.screen.query_one("#menu", OptionList)
    return [menu.get_option_at_index(i).id for i in range(menu.option_count)]


async def refresh(pilot, home: HomeScreen) -> None:
    home._refresh_soon()
    await settle(pilot)


async def test_an_api_that_stops_answering_is_a_notice_after_two_refreshes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(pilot)
        home = app.screen
        assert isinstance(home, HomeScreen)

        async def silent() -> int | None:
            return None

        monkeypatch.setattr(sim, "api_status", silent)
        await refresh(pilot, home)  # one refresh: could be an ordinary restart
        assert "not answering" not in text_of(app, "#notices")
        assert "running" in text_of(app, "#api-status")
        await refresh(pilot, home)
        assert "The API is not answering." in text_of(app, "#notices")
        assert text_of(app, "#api-status") == "● not answering"
        assert app.screen.query_one("#api-status").has_class("failed")
        assert menu_ids(app)[0] == "notice-restart"  # no previous version to put back

        monkeypatch.undo()
        await refresh(pilot, home)
        assert "not answering" not in text_of(app, "#notices")
        assert "running" in text_of(app, "#api-status")


async def test_a_crash_looping_api_is_reported_although_systemd_says_activating(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    sim = SimServer(tmp_path)
    real_unit = sim.unit

    async def crash_loop(name: str) -> UnitState:
        if name == API_UNIT:  # Restart=on-failure: "activating (auto-restart)" between tries
            return UnitState("activating", "exit-code", None, sim.now())
        return await real_unit(name)

    async def silent() -> int | None:
        return None

    monkeypatch.setattr(sim, "unit", crash_loop)
    monkeypatch.setattr(sim, "api_status", silent)
    app = AdminApp(sim)
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(pilot)  # opening refreshes twice: before and after the GitHub check
        assert "The API is not answering." in text_of(app, "#notices")
        assert text_of(app, "#api-status") == "● not answering"


async def test_no_answer_during_an_update_is_not_a_notice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(pilot)
        home = app.screen
        assert isinstance(home, HomeScreen)

        async def silent() -> int | None:
            return None

        monkeypatch.setattr(sim, "api_status", silent)
        await sim.start("wcapi-update.service")  # 11 s, then wcapi-apply for 3 s
        for _ in range(4):
            await refresh(pilot, home)
            assert "not answering" not in text_of(app, "#notices")
            await sim.sleep(3)
        assert "An update is in progress." in text_of(app, "#notices")


async def test_a_failed_github_check_is_shown(tmp_path: Path):
    sim = SimServer(tmp_path, Scenario(fetch_fails=True))
    app = AdminApp(sim)
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(pilot)
        assert text_of(app, "#version-check").startswith("✗ could not check GitHub")
        assert "changes" not in text_of(app, "#notices")
        sim.scenario.fetch_fails = False
        await pilot.press("r")
        await settle(pilot)
        assert "2 changes on GitHub" in text_of(app, "#version-check")


async def test_a_preflight_that_cannot_run_is_setup_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    sim = SimServer(tmp_path)

    async def no_journalctl():
        raise ServerError("The command could not be started.", "journalctl: not found")

    monkeypatch.setattr(sim, "preflight", no_journalctl)
    app = AdminApp(sim)
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(pilot)
        assert isinstance(app.screen, SetupScreen)
        assert text_of(app, "#setup-message") == (
            "Setup incomplete: journalctl or git could not be run on this server."
        )


async def test_a_missing_settings_file_is_setup_incomplete(tmp_path: Path):
    sim = SimServer(tmp_path)
    sim.sync_env.unlink()
    app = AdminApp(sim)
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(pilot)
        assert isinstance(app.screen, SetupScreen)
        assert text_of(app, "#setup-message") == (
            "Setup incomplete: a settings file in /etc/wcapi is missing or cannot be read."
        )
        assert sim.started == []  # stopped before the GitHub check


def test_demo_removes_its_folder_on_exit(monkeypatch: pytest.MonkeyPatch):
    roots: list[Path] = []

    def run(self: AdminApp, *args, **kwargs) -> None:
        roots.append(self.server.api_env.parent)
        assert self.server.api_env.exists()

    monkeypatch.setattr(AdminApp, "run", run)
    assert main(["--demo"]) == 0
    assert len(roots) == 1 and not roots[0].exists()
