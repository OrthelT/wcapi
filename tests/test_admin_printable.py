"""Untrusted text never reaches the terminal with control characters in it."""

from dataclasses import replace
from pathlib import Path

import pytest
from textual.coordinate import Coordinate
from textual.widgets import DataTable

from admin_util import settle, text_of
from wcapi import tokens
from wcapi.admin.app import AdminApp
from wcapi.admin.backend import UPDATE_UNIT, Commit
from wcapi.admin.health import HealthResult
from wcapi.admin.screens.home import HomeScreen
from wcapi.admin.screens.tokens import TokensScreen
from wcapi.admin.screens.update import UpdateScreen
from wcapi.admin.sim import SimServer
from wcapi.admin.widgets import ResultPanel, printable

ESC = "\x1b"
EVIL = "a\x1b[31mb\x1b]0;x\x07c"


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("a\x1bb", "a�b"),
        ("a\x00b", "a�b"),
        ("a\x7fb", "a�b"),
        ("a\x85b", "a�b"),
        ("a‮b", "a�b"),
        ("a⁦b⁩", "a�b�"),
        ("a\tb", "a    b"),
        ("a\nb", "a\nb"),
        ("冬季飓风 ✓ é", "冬季飓风 ✓ é"),
    ],
)
def test_printable(raw: str, shown: str):
    assert printable(raw) == shown


def test_printable_leaves_no_control_character():
    assert ESC not in printable(EVIL) and "\x07" not in printable(EVIL)


async def test_result_panel_summary_and_details(tmp_path: Path):
    app = AdminApp(SimServer(tmp_path))
    async with app.run_test(size=(100, 30)) as pilot:
        await settle(pilot)
        panel = ResultPanel()
        await app.screen.mount(panel)
        panel.show(HealthResult(False, EVIL, (EVIL, "second")))
        await pilot.pause()
        assert ESC not in text_of(app, "#result")
        assert ESC not in text_of(app, "#details-text")
        panel.show_working(EVIL)
        await pilot.pause()
        assert ESC not in text_of(app, "#result")


async def test_home_version_subject(tmp_path: Path):
    sim = SimServer(tmp_path)
    real = sim.git

    async def git():
        state = await real()
        return replace(state, head=Commit(state.head.sha, EVIL))

    sim.git = git  # type: ignore[method-assign]
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        await settle(pilot)
        assert isinstance(app.screen, HomeScreen)
        assert ESC not in text_of(app, "#version")
        assert "a" in text_of(app, "#version")


async def test_update_screen_texts(tmp_path: Path):
    sim = SimServer(tmp_path)
    sim.pending_subjects = [EVIL]
    sim.extra_changed_paths = [("M", "deploy/Caddy\x1bfile"), ("M", "deploy/x\x1by.service")]
    app = AdminApp(sim)
    async with app.run_test(size=(100, 40)) as pilot:
        await settle(pilot)
        app.push_screen(UpdateScreen("offer"))
        await settle(pilot)
        for selector in ("#update-changes", "#update-manual", "#update-service-files"):
            assert ESC not in text_of(app, selector), selector
        assert "x" in text_of(app, "#update-service-files")
        await pilot.click("#update-now")
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await settle(pilot)
        sim.log(UPDATE_UNIT, EVIL)
        await pilot.click("#show-details")
        await pilot.pause()
        assert ESC not in text_of(app, "#update-log")


async def test_token_names_in_table_and_confirmations(tmp_path: Path, monkeypatch):
    sim = SimServer(tmp_path)
    real = tokens.users

    def users(path):
        return [user.model_copy(update={"username": EVIL}) for user in real(path)][:1]

    monkeypatch.setattr(tokens, "users", users)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        await settle(pilot)
        app.push_screen(TokensScreen())
        await settle(pilot)
        table = app.screen.query_one("#tokens", DataTable)
        assert ESC not in table.get_cell_at(Coordinate(0, 0)).plain
        await pilot.press("p")
        await pilot.pause()
        assert ESC not in text_of(app, "#confirm-text")
        await pilot.press("escape")
        await pilot.pause()
        await pilot.press("x")
        await pilot.pause()
        assert ESC not in text_of(app, "#confirm-text")
