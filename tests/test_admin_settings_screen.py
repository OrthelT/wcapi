import asyncio
from pathlib import Path

import pytest
from textual.widgets import Input, RadioButton

from admin_util import settle, text_of
from wcapi import envfile
from wcapi.admin.app import AdminApp
from wcapi.admin.backend import API_UNIT, SYNC_UNIT, ServerError
from wcapi.admin.screens.home import HomeScreen
from wcapi.admin.screens.settings import SettingsScreen
from wcapi.admin.screens.setup import SetupScreen
from wcapi.admin.sim import Scenario, SimServer


async def open_settings(pilot) -> None:
    await settle(pilot)
    pilot.app.push_screen(SettingsScreen())
    await settle(pilot)


def value(path: Path, key: str) -> str | None:
    return envfile.get_value(envfile.read_lines(path), key)


def set_value(path: Path, key: str, new: str) -> None:
    envfile.write_lines(path, envfile.set_value(envfile.read_lines(path), key, new))


def shown_text(app: AdminApp) -> str:
    """Everything rendered by every widget of every screen on the stack."""
    parts = []
    for screen in app.screen_stack:
        for widget in screen.query("*"):
            rendered = widget.render()
            parts.append(str(getattr(rendered, "plain", rendered)))
    return " ".join(parts)


async def test_shows_current_values_without_the_credential(tmp_path: Path):
    sim = SimServer(tmp_path)
    secret = value(sim.sync_env, "WCAPI_TURSO_AUTH_TOKEN")
    assert secret
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_settings(pilot)
        assert app.screen.query_one("#interval", Input).value == "5"
        assert "libsql://wcmkt-demo.turso.io" in text_of(app, "#turso-url")
        assert text_of(app, "#credential-state") == "set"
        assert app.screen.query_one("#origins-any", RadioButton).value is True
        shown = " ".join(str(w.render()) for w in app.screen.query("Static, Label"))
        assert secret not in shown


async def test_interval_change_restarts_only_the_data_sync(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_settings(pilot)
        app.screen.query_one("#interval", Input).value = "10"
        await pilot.click("#settings-save")
        await pilot.pause()
        assert "Save and restart Data sync?" in text_of(app, "#confirm-text")
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert sim.restarts == [(SYNC_UNIT,)]
        assert app.screen.query_one("#result").has_class("ok")
    assert value(sim.sync_env, "WCAPI_SYNC_INTERVAL_MINUTES") == "10"


async def test_invalid_input_writes_nothing(tmp_path: Path):
    sim = SimServer(tmp_path)
    before = (sim.api_env.read_text(), sim.sync_env.read_text())
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_settings(pilot)
        app.screen.query_one("#interval", Input).value = "0"
        await pilot.click("#settings-save")
        await settle(pilot)
        assert "1 to 1440" in text_of(app, "#settings-error")
        app.screen.query_one("#interval", Input).value = "5"
        await pilot.click("#origins-only")
        app.screen.query_one("#origins", Input).value = "http://insecure.example"
        await pilot.click("#settings-save")
        await settle(pilot)
        assert "https://example.com" in text_of(app, "#settings-error")
    assert (sim.api_env.read_text(), sim.sync_env.read_text()) == before
    assert sim.restarts == []


async def test_credential_is_replaced_and_never_shown(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_settings(pilot)
        await pilot.click("#credential-replace")
        await pilot.pause()
        field = app.screen.query_one("#credential", Input)
        assert field.password is True
        field.value = "brand-new-secret"
        await pilot.click("#settings-save")
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert app.screen.query_one("#credential", Input).value == ""
        shown = " ".join(str(w.render()) for w in app.screen.query("Static, Label"))
        assert "brand-new-secret" not in shown
    assert value(sim.sync_env, "WCAPI_TURSO_AUTH_TOKEN") == "brand-new-secret"


async def test_origins_change_with_failed_health_can_be_put_back(tmp_path: Path):
    sim = SimServer(tmp_path, Scenario(api_down_after_env_change=True))
    original = sim.api_env.read_text()
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_settings(pilot)
        await pilot.click("#origins-only")
        app.screen.query_one("#origins", Input).value = "https://a.example"
        await pilot.click("#settings-save")
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert sim.restarts == [(API_UNIT,)]
        assert app.screen.query_one("#result").has_class("failed")
        await pilot.click("#put-back")
        await settle(pilot)
        assert app.screen.query_one("#origins-any", RadioButton).value is True
    assert sim.api_env.read_text() == original


async def test_nothing_changed_is_said_and_nothing_restarts(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_settings(pilot)
        await pilot.click("#settings-save")
        await settle(pilot)
        assert text_of(app, "#settings-error") == "Nothing was changed."
        assert isinstance(app.screen, SettingsScreen)
    assert sim.restarts == []


async def test_both_services_are_confirmed_and_restarted_sync_first(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_settings(pilot)
        app.screen.query_one("#interval", Input).value = "7"
        await pilot.click("#origins-only")
        app.screen.query_one("#origins", Input).value = "https://a.example https://b.example"
        await pilot.click("#settings-save")
        await pilot.pause()
        text = text_of(app, "#confirm-text")
        assert text.startswith("Save and restart Data sync and API? ")
        assert "Data pulls pause" in text and "API will be unavailable" in text
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert sim.restarts == [(SYNC_UNIT, API_UNIT)]
        assert (
            app.screen.query_one("#origins", Input).value == "https://a.example, https://b.example"
        )
        assert app.screen.query_one("#origins", Input).disabled is False


async def test_origins_field_is_enabled_only_with_only_these(tmp_path: Path):
    app = AdminApp(SimServer(tmp_path))
    async with app.run_test(size=(100, 34)) as pilot:
        await open_settings(pilot)
        assert app.screen.query_one("#origins", Input).disabled is True
        await pilot.click("#origins-only")
        assert app.screen.query_one("#origins", Input).disabled is False
        await pilot.click("#origins-any")
        assert app.screen.query_one("#origins", Input).disabled is True


async def test_unreadable_interval_opens_and_save_repairs_it(tmp_path: Path):
    sim = SimServer(tmp_path)
    set_value(sim.sync_env, "WCAPI_SYNC_INTERVAL_MINUTES", "soon")
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_settings(pilot)
        assert isinstance(app.screen, SettingsScreen)
        assert text_of(app, "#settings-error") == (
            "A setting could not be read. Check the values and press Save to repair it."
        )
        assert app.screen.query_one("#interval", Input).value == "5"
        await pilot.click("#settings-save")
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert sim.restarts == [(SYNC_UNIT,)]
        assert text_of(app, "#settings-error") == ""
    assert value(sim.sync_env, "WCAPI_SYNC_INTERVAL_MINUTES") == "5"


@pytest.mark.parametrize("text", ["nan", "inf", "1e400"])
async def test_non_finite_interval_opens_and_save_repairs_it(tmp_path: Path, text: str):
    sim = SimServer(tmp_path)
    set_value(sim.sync_env, "WCAPI_SYNC_INTERVAL_MINUTES", text)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_settings(pilot)
        assert isinstance(app.screen, SettingsScreen)
        assert app.screen.query_one("#interval", Input).value == "5"
        await pilot.click("#settings-save")
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await settle(pilot)
    assert value(sim.sync_env, "WCAPI_SYNC_INTERVAL_MINUTES") == "5"


async def test_unreadable_origins_are_repaired_the_same_way(tmp_path: Path):
    sim = SimServer(tmp_path)
    set_value(sim.api_env, "WCAPI_CORS_ALLOW_ORIGINS", "nope")
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_settings(pilot)
        assert "could not be read" in text_of(app, "#settings-error")
        await pilot.click("#settings-save")
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert sim.restarts == [(API_UNIT,)]
    assert value(sim.api_env, "WCAPI_CORS_ALLOW_ORIGINS") == '["*"]'


async def test_home_menu_opens_settings(tmp_path: Path):
    app = AdminApp(SimServer(tmp_path))
    async with app.run_test(size=(100, 34)) as pilot:
        await settle(pilot)
        assert isinstance(app.screen, HomeScreen)
        app.screen.open_entry("settings")
        await settle(pilot)
        assert isinstance(app.screen, SettingsScreen)
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, HomeScreen)


async def test_secret_is_in_no_widget_and_not_on_the_clipboard_after_a_save(tmp_path: Path):
    sim = SimServer(tmp_path)
    secret = "very-secret-credential-123"
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_settings(pilot)
        await pilot.click("#credential-replace")
        app.screen.query_one("#credential", Input).value = secret
        await pilot.click("#settings-save")
        await pilot.pause()
        assert secret not in shown_text(app)  # the dialog is open; the field is already empty
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert secret not in shown_text(app)
        for screen in app.screen_stack:
            for field in screen.query(Input):
                assert secret not in field.value
        assert secret not in app.clipboard
    assert value(sim.sync_env, "WCAPI_TURSO_AUTH_TOKEN") == secret


async def test_credential_is_emptied_after_every_kind_of_attempt(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_settings(pilot)

        async def attempt(secret: str, interval: str, answer: str | None) -> None:
            await pilot.click("#credential-replace")
            app.screen.query_one("#credential", Input).value = secret
            app.screen.query_one("#interval", Input).value = interval
            await pilot.click("#settings-save")
            await pilot.pause()
            if answer is not None:
                await pilot.click(answer)
            await settle(pilot)
            assert isinstance(app.screen, SettingsScreen)
            field = app.screen.query_one("#credential", Input)
            assert field.value == "" and not field.display

        await attempt("secret-one", "0", None)  # validation error
        await attempt("secret-two", "5", "#confirm-no")  # cancelled
        await attempt("secret-three", "5", "#confirm-yes")  # success
        sim.scenario.api_down_after_env_change = True
        await attempt("secret-four", "5", "#confirm-yes")  # API down, sync fine
    assert value(sim.sync_env, "WCAPI_TURSO_AUTH_TOKEN") == "secret-four"


async def test_failed_health_after_a_credential_change_keeps_the_secret_out(tmp_path: Path):
    sim = SimServer(tmp_path, Scenario(api_down_after_env_change=True))
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_settings(pilot)
        await pilot.click("#origins-only")
        app.screen.query_one("#origins", Input).value = "https://a.example"
        await pilot.click("#credential-replace")
        app.screen.query_one("#credential", Input).value = "secret-xyz"
        await pilot.click("#settings-save")
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert app.screen.query_one("#result").has_class("failed")
        assert app.screen.query_one("#credential", Input).value == ""
        assert "secret-xyz" not in shown_text(app)


async def test_server_error_shows_details_and_offers_put_back(tmp_path: Path):
    sim = SimServer(tmp_path)

    async def refuse(units):
        raise ServerError("Could not restart the data sync.", "line one")

    sim.restart = refuse  # type: ignore[method-assign]
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_settings(pilot)
        app.screen.query_one("#interval", Input).value = "9"
        await pilot.click("#settings-save")
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert text_of(app, "#result") == "Could not restart the data sync."
        assert app.screen.query_one("#result").has_class("failed")
        assert app.screen.query("#put-back")
        assert text_of(app, "#details-text") == "line one"


async def test_refused_restart_leaves_the_files_and_shows_setup(tmp_path: Path):
    sim = SimServer(tmp_path)
    before = (sim.api_env.read_bytes(), sim.sync_env.read_bytes())
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_settings(pilot)
        sim.scenario.not_permitted = True
        await pilot.click("#credential-replace")
        app.screen.query_one("#credential", Input).value = "never-written"
        app.screen.query_one("#interval", Input).value = "9"
        await pilot.click("#settings-save")
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert isinstance(app.screen, SetupScreen)
        assert "never-written" not in shown_text(app)
    assert (sim.api_env.read_bytes(), sim.sync_env.read_bytes()) == before


async def test_escape_and_buttons_do_nothing_while_a_save_runs(tmp_path: Path):
    sim = SimServer(tmp_path)
    release = asyncio.Event()
    real_restart = sim.restart

    async def slow_restart(units):
        await release.wait()
        await real_restart(units)

    sim.restart = slow_restart  # type: ignore[method-assign]
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_settings(pilot)
        app.screen.query_one("#interval", Input).value = "10"
        await pilot.click("#settings-save")
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await pilot.pause()
        await pilot.press("escape")
        await pilot.click("#settings-back")
        await pilot.click("#settings-save")
        await pilot.pause()
        assert isinstance(app.screen, SettingsScreen)
        assert text_of(app, "#result") == "Saving the settings…"
        release.set()
        await settle(pilot)
        assert app.screen.query_one("#result").has_class("ok")
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, HomeScreen)


async def test_escape_does_nothing_while_putting_back(tmp_path: Path):
    sim = SimServer(tmp_path, Scenario(api_down_after_env_change=True))
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_settings(pilot)
        await pilot.click("#origins-only")
        app.screen.query_one("#origins", Input).value = "https://a.example"
        await pilot.click("#settings-save")
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await settle(pilot)
        release = asyncio.Event()
        real_restart = sim.restart

        async def slow_restart(units):
            await release.wait()
            await real_restart(units)

        sim.restart = slow_restart  # type: ignore[method-assign]
        await pilot.click("#put-back")
        await pilot.pause()
        await pilot.press("escape")
        await pilot.click("#settings-back")
        await pilot.pause()
        assert isinstance(app.screen, SettingsScreen)
        assert text_of(app, "#result") == "Putting back the previous settings…"
        release.set()
        await settle(pilot)
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, HomeScreen)


async def test_every_control_fits_80_by_24(tmp_path: Path):
    size = (80, 24)
    app = AdminApp(SimServer(tmp_path))
    async with app.run_test(size=size) as pilot:
        await open_settings(pilot)
        await pilot.click("#credential-replace")
        await pilot.click("#origins-only")
        await pilot.pause()
        for ident in (
            "interval",
            "turso-url",
            "credential-replace",
            "origins-mode",
            "origins",
            "settings-save",
            "settings-back",
        ):
            region = app.screen.query_one(f"#{ident}").region
            assert region.width > 0 and region.height > 0, ident
            assert region.right <= size[0] and region.bottom <= size[1], (ident, region)


async def test_server_error_before_the_write_offers_no_put_back(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_settings(pilot)

        async def refuse(name):
            raise ServerError("Could not read the service.", "line one")

        sim.unit = refuse  # type: ignore[method-assign]
        app.screen.query_one("#interval", Input).value = "9"
        await pilot.click("#settings-save")
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert text_of(app, "#result") == "Could not read the service."
        assert app.screen.query_one("#result").has_class("failed")
        assert not app.screen.query("#put-back")
        assert isinstance(app.screen, SettingsScreen)
    assert value(sim.sync_env, "WCAPI_SYNC_INTERVAL_MINUTES") is None  # nothing was written
    assert sim.restarts == []


async def test_replace_then_save_with_nothing_typed_leaves_the_credential_alone(tmp_path: Path):
    sim = SimServer(tmp_path)
    secret = value(sim.sync_env, "WCAPI_TURSO_AUTH_TOKEN")
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_settings(pilot)
        await pilot.click("#credential-replace")
        app.screen.query_one("#interval", Input).value = "9"
        await pilot.click("#settings-save")
        await pilot.pause()
        error = app.screen_stack[-2].query_one("#settings-error")
        assert "blank" not in str(error.render())
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert sim.restarts == [(SYNC_UNIT,)]
    assert value(sim.sync_env, "WCAPI_TURSO_AUTH_TOKEN") == secret
    assert value(sim.sync_env, "WCAPI_SYNC_INTERVAL_MINUTES") == "9"


async def test_copy_and_cut_from_the_credential_field_leave_the_secret_off_the_clipboard(
    tmp_path: Path,
):
    sim = SimServer(tmp_path)
    secret = "very-secret-credential-123"
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_settings(pilot)
        await pilot.click("#credential-replace")
        field = app.screen.query_one("#credential", Input)
        field.value = secret
        field.focus()
        await pilot.pause()
        field.action_select_all()
        await pilot.press("ctrl+c")
        await pilot.press("ctrl+x")
        field.action_copy()
        field.action_cut()
        await pilot.pause()
        assert secret not in app.clipboard
        assert field.value == secret  # cut removed nothing either
