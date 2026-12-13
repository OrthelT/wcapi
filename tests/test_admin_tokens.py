import asyncio
from pathlib import Path

import pytest
from textual.widgets import DataTable, Input, OptionList

from admin_util import settle, text_of
from wcapi import tokens
from wcapi.admin.app import AdminApp
from wcapi.admin.backend import API_UNIT, ServerError
from wcapi.admin.screens.home import HomeScreen
from wcapi.admin.screens.setup import SetupScreen
from wcapi.admin.screens.tokens import TokenForm, TokenReveal, TokensScreen
from wcapi.admin.sim import Scenario, SimServer
from wcapi.api.auth import hash_token
from wcapi.config import Settings


async def open_tokens(pilot) -> None:
    await settle(pilot)
    pilot.app.push_screen(TokensScreen())
    await settle(pilot)


def names(sim: SimServer) -> list[str]:
    return [u.username for u in tokens.users(sim.api_env)]


def digests(text: str) -> set[str]:
    return {part for part in text.split('"') if len(part) == 64}


async def test_table_lists_tokens(tmp_path: Path):
    app = AdminApp(SimServer(tmp_path))
    async with app.run_test(size=(100, 30)) as pilot:
        await open_tokens(pilot)
        assert app.screen.query_one("#tokens", DataTable).row_count == 3
        assert text_of(app, "#token-count") == "3 issued"


async def test_new_token_is_revealed_once_and_works(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        await open_tokens(pilot)
        await pilot.press("n")
        await pilot.pause()
        assert isinstance(app.screen, TokenForm)
        await pilot.click("#token-name")
        await pilot.press(*"carol")
        await pilot.click("#feature-MARKETS")
        await pilot.click("#token-save")
        await settle(pilot)
        assert isinstance(app.screen, TokenReveal)
        token = text_of(app, "#token-value")
        assert sim.restarts == [(API_UNIT,)]
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, TokenReveal)  # stays until confirmed
        await pilot.click("#token-copy")
        await pilot.pause()
        assert app.clipboard == token
        await pilot.click("#token-done")
        await settle(pilot)
        assert isinstance(app.screen, TokensScreen)
        assert app.clipboard != token  # a later ctrl+v must not paste the secret
        # The token is gone from every screen on the stack.
        for screen in app.screen_stack:
            for widget in screen.query("*"):
                rendered = widget.render()
                assert token not in str(getattr(rendered, "plain", rendered))
    user = Settings(_env_file=sim.api_env).api_tokens[hash_token(token)]  # type: ignore[call-arg]
    assert user.username == "carol" and user.features == frozenset({"MARKETS"})
    assert token not in sim.api_env.read_text()


@pytest.mark.parametrize("name", ["", "has space", "a" * 65, "alice-frontend", "[bold]"])
async def test_bad_names_are_refused_in_the_form(tmp_path: Path, name: str):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        await open_tokens(pilot)
        await pilot.press("n")
        await pilot.pause()
        app.screen.query_one("#token-name", Input).value = name
        await pilot.click("#token-save")
        await settle(pilot)
        assert isinstance(app.screen, TokenForm)
        assert text_of(app, "#token-error") != ""
    assert sim.restarts == [] and len(names(sim)) == 3


async def test_form_follows_tokens_features(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(tokens, "FEATURES", (*tokens.FEATURES, "KILLS"))
    app = AdminApp(SimServer(tmp_path))
    async with app.run_test(size=(100, 30)) as pilot:
        await open_tokens(pilot)
        await pilot.press("n")
        await pilot.pause()
        assert app.screen.query("#feature-KILLS")
        assert "MCP market tools" in text_of(app, "#help-MARKETS")


async def test_change_access_keeps_the_token(tmp_path: Path):
    sim = SimServer(tmp_path)
    before = sim.api_env.read_text()
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        await open_tokens(pilot)
        await pilot.press("down", "enter")  # second row: bob-sheets
        await pilot.pause()
        await pilot.click("#feature-DOCTRINES")
        await pilot.click("#token-save")
        await settle(pilot)
    bob = next(u for u in tokens.users(sim.api_env) if u.username == "bob-sheets")
    assert bob.features == frozenset({"MARKETS", "DOCTRINES"})
    assert digests(sim.api_env.read_text()) == digests(before)


async def test_revoke_and_replace_confirm_by_name(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        await open_tokens(pilot)
        await pilot.press("x")
        await pilot.pause()
        assert "Revoke the token for alice-frontend?" in text_of(app, "#confirm-text")
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert names(sim) == ["bob-sheets", "status-page"]
        await pilot.press("p")
        await pilot.pause()
        assert "Replace the token for bob-sheets?" in text_of(app, "#confirm-text")
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert isinstance(app.screen, TokenReveal)


async def test_failed_health_offers_put_back(tmp_path: Path):
    sim = SimServer(tmp_path, Scenario(api_down_after_env_change=True))
    original = sim.api_env.read_text()
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        await open_tokens(pilot)
        await pilot.press("x")
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert app.screen.query_one("#result").has_class("failed")
        await pilot.click("#put-back")
        await settle(pilot)
        assert app.screen.query_one("#result").has_class("ok")
    assert sim.api_env.read_text() == original


async def test_failed_health_after_new_still_reveals_the_token(tmp_path: Path):
    sim = SimServer(tmp_path, Scenario(api_down_after_env_change=True))
    original = sim.api_env.read_text()
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        await open_tokens(pilot)
        await pilot.press("n")
        await pilot.pause()
        app.screen.query_one("#token-name", Input).value = "carol"
        await pilot.click("#token-save")
        await settle(pilot)
        assert isinstance(app.screen, TokenReveal)
        token = text_of(app, "#token-value")
        await pilot.click("#token-done")
        await settle(pilot)
        assert isinstance(app.screen, TokensScreen)
        assert app.screen.query_one("#result").has_class("failed")
        for widget in app.screen.query("*"):
            rendered = widget.render()
            assert token not in str(getattr(rendered, "plain", rendered))
        await pilot.click("#put-back")
        await pilot.pause()
        assert "The token you just created will stop working." in text_of(app, "#confirm-text")
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert app.screen.query_one("#result").has_class("ok")
    assert sim.api_env.read_text() == original


async def test_token_error_is_one_sentence_and_nothing_restarts(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        await open_tokens(pilot)
        tokens.revoke(sim.api_env, "alice-frontend")  # the file changes underneath
        await pilot.press("x")
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert isinstance(app.screen, TokensScreen)
        assert text_of(app, "#result") == "No token for 'alice-frontend'."
        assert app.screen.query_one("#result").has_class("failed")
    assert sim.restarts == []


async def test_escape_and_keys_do_nothing_while_a_change_runs(tmp_path: Path):
    sim = SimServer(tmp_path)
    release = asyncio.Event()
    real_restart = sim.restart

    async def slow_restart(units):
        await release.wait()
        await real_restart(units)

    sim.restart = slow_restart  # type: ignore[method-assign]
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        await open_tokens(pilot)
        await pilot.press("x")
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await pilot.pause()
        await pilot.press("escape", "n", "x", "p", "enter")
        await pilot.pause()
        assert isinstance(app.screen, TokensScreen)
        assert text_of(app, "#result") == "Changing the tokens…"
        release.set()
        await settle(pilot)
        assert app.screen.query_one("#result").has_class("ok")
        assert names(sim) == ["bob-sheets", "status-page"]
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, HomeScreen)


async def test_home_shows_and_updates_the_token_count(tmp_path: Path):
    app = AdminApp(SimServer(tmp_path))
    async with app.run_test(size=(100, 30)) as pilot:
        await settle(pilot)
        menu = app.screen.query_one("#menu", OptionList)
        assert "3 issued" in str(menu.get_option("tokens").prompt)
        await pilot.press("down", "down", "enter")
        await settle(pilot)
        assert isinstance(app.screen, TokensScreen)
        await pilot.press("x")
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await settle(pilot)
        await pilot.press("escape")
        await settle(pilot)
        assert isinstance(app.screen, HomeScreen)
        menu = app.screen.query_one("#menu", OptionList)
        assert "2 issued" in str(menu.get_option("tokens").prompt)


def assert_inside(app: AdminApp, ids: list[str], size: tuple[int, int]) -> None:
    """Every widget whose id equals one of `ids` or starts with one ending in `-`."""
    found = [
        w
        for w in app.screen.query("*")
        if w.id and any(w.id == i or (i.endswith("-") and w.id.startswith(i)) for i in ids)
    ]
    assert len(found) >= len(ids)
    for widget in found:
        region = widget.region
        assert region.width > 0 and region.height > 0, widget.id
        assert region.right <= size[0] and region.bottom <= size[1], (widget.id, region)


async def test_form_and_reveal_fit_80_by_24(tmp_path: Path):
    size = (80, 24)
    app = AdminApp(SimServer(tmp_path))
    async with app.run_test(size=size) as pilot:
        await open_tokens(pilot)
        await pilot.press("n")
        await pilot.pause()
        assert isinstance(app.screen, TokenForm)
        assert app.screen.query("#feature-MARKETS") and app.screen.query("#help-DOCTRINES")
        assert_inside(
            app,
            ["token-name", "feature-", "help-", "token-save", "token-cancel"],
            size,
        )
        app.pop_screen()
        await pilot.pause()
        app.push_screen(TokenReveal("carol", "x" * 43))
        await pilot.pause()
        assert_inside(app, ["token-value", "token-copy", "token-done"], size)
        assert app.screen.query_one("#token-value").region.height == 1


async def test_server_error_after_the_write_still_reveals_the_token(tmp_path: Path):
    sim = SimServer(tmp_path)

    async def refuse(units):
        raise ServerError("Could not restart the API.", "line one")

    sim.restart = refuse  # type: ignore[method-assign]
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        await open_tokens(pilot)
        await pilot.press("n")
        await pilot.pause()
        app.screen.query_one("#token-name", Input).value = "carol"
        await pilot.click("#token-save")
        await settle(pilot)
        assert isinstance(app.screen, TokenReveal)
        token = text_of(app, "#token-value")
        await pilot.click("#token-done")
        await settle(pilot)
        assert isinstance(app.screen, TokensScreen)
        assert text_of(app, "#result") == "Could not restart the API."
        assert app.screen.query_one("#result").has_class("failed")
        assert app.screen.query("#put-back")
    user = Settings(_env_file=sim.api_env).api_tokens[hash_token(token)]  # type: ignore[call-arg]
    assert user.username == "carol"


async def test_refused_restart_after_new_leaves_the_file_and_shows_setup(tmp_path: Path):
    sim = SimServer(tmp_path)
    before = sim.api_env.read_bytes()
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        await open_tokens(pilot)
        sim.scenario.not_permitted = True
        await pilot.press("n")
        await pilot.pause()
        app.screen.query_one("#token-name", Input).value = "carol"
        await pilot.click("#token-save")
        await settle(pilot)
        assert isinstance(app.screen, SetupScreen)
        assert not any(isinstance(s, TokenReveal) for s in app.screen_stack)
    assert sim.api_env.read_bytes() == before
    assert len(names(sim)) == 3


async def test_change_access_form_wording_and_unchanged_save_is_a_no_op(tmp_path: Path):
    sim = SimServer(tmp_path)
    before = sim.api_env.read_bytes()
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        await open_tokens(pilot)
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, TokenForm)
        texts = [text_of(app, f"#{w.id}") for w in app.screen.query("Static") if w.id]
        assert not any("Creating a token" in t for t in texts)
        assert any(t == "Saving restarts the API (about 2 seconds)." for t in texts)
        await pilot.click("#token-save")
        await settle(pilot)
        assert isinstance(app.screen, TokensScreen)
    assert sim.restarts == [] and sim.api_env.read_bytes() == before


async def test_new_form_keeps_the_creating_wording(tmp_path: Path):
    app = AdminApp(SimServer(tmp_path))
    async with app.run_test(size=(100, 30)) as pilot:
        await open_tokens(pilot)
        await pilot.press("n")
        await pilot.pause()
        texts = [text_of(app, f"#{w.id}") for w in app.screen.query("Static") if w.id]
        assert "Creating a token restarts the API (about 2 seconds)." in texts


async def test_server_error_before_the_write_offers_no_put_back(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        await open_tokens(pilot)

        async def refuse(name):
            raise ServerError("Could not read the service.", "line one")

        sim.unit = refuse  # type: ignore[method-assign]
        await pilot.press("n")
        await pilot.pause()
        app.screen.query_one("#token-name", Input).value = "dave"
        await pilot.click("#token-save")
        await settle(pilot)
        assert isinstance(app.screen, TokensScreen)
        assert text_of(app, "#result") == "Could not read the service."
        assert not app.screen.query("#put-back")
    assert "dave" not in sim.api_env.read_text()
