from pathlib import Path

import pytest

from wcapi import envfile, tokens
from wcapi.admin import settings
from wcapi.admin.backend import API_UNIT, SYNC_UNIT
from wcapi.admin.sim import SimServer


@pytest.fixture
def sim(tmp_path: Path) -> SimServer:
    return SimServer(tmp_path)


def test_load_defaults(sim: SimServer):
    view = settings.load(sim.api_env, sim.sync_env)
    assert view == settings.SettingsView(5, "libsql://wcmkt-demo.turso.io", True, True, ())


@pytest.mark.parametrize("text", ["0", "1441", "2.5", "five", "", "-3"])
def test_parse_interval_rejects(text: str):
    with pytest.raises(settings.SettingsError, match="1 to 1440"):
        settings.parse_interval(text)


def test_parse_interval_accepts_bounds():
    assert settings.parse_interval(" 1 ") == 1 and settings.parse_interval("1440") == 1440


def test_parse_origins():
    assert settings.parse_origins("https://a.example, https://b.example:8443") == (
        "https://a.example",
        "https://b.example:8443",
    )
    for bad in ["", "http://a.example", "https://a.example/path", "a.example", "https://"]:
        with pytest.raises(settings.SettingsError, match="https://example.com"):
            settings.parse_origins(bad)


def test_edits_lists_only_what_changed(sim: SimServer):
    view = settings.load(sim.api_env, sim.sync_env)
    assert (
        settings.edits(
            view,
            sim.api_env,
            sim.sync_env,
            interval=5,
            any_origin=True,
            origins=(),
            credential=None,
        )
        == []
    )
    changed = settings.edits(
        view,
        sim.api_env,
        sim.sync_env,
        interval=10,
        any_origin=False,
        origins=("https://a.example",),
        credential="new-secret",
    )
    assert [(e.path, e.key, e.unit) for e in changed] == [
        (sim.sync_env, "WCAPI_SYNC_INTERVAL_MINUTES", SYNC_UNIT),
        (sim.sync_env, "WCAPI_TURSO_AUTH_TOKEN", SYNC_UNIT),
        (sim.api_env, "WCAPI_CORS_ALLOW_ORIGINS", API_UNIT),
    ]
    assert changed[2].value == '["https://a.example"]'
    assert "new-secret" not in repr(changed)


def test_write_rereads_the_file_so_a_new_token_survives(sim: SimServer):
    view = settings.load(sim.api_env, sim.sync_env)  # the screen opens
    tokens.add(sim.api_env, "issued-meanwhile", ["MARKETS"])  # another session
    settings.write(
        settings.edits(
            view,
            sim.api_env,
            sim.sync_env,
            interval=5,
            any_origin=False,
            origins=("https://a.example",),
            credential=None,
        )
    )
    assert "issued-meanwhile" in [u.username for u in tokens.users(sim.api_env)]
    lines = envfile.read_lines(sim.api_env)
    assert envfile.get_value(lines, "WCAPI_CORS_ALLOW_ORIGINS") == '["https://a.example"]'


def test_write_keeps_turso_url_and_replaces_credential(sim: SimServer):
    view = settings.load(sim.api_env, sim.sync_env)
    settings.write(
        settings.edits(
            view,
            sim.api_env,
            sim.sync_env,
            interval=5,
            any_origin=True,
            origins=(),
            credential="new-secret",
        )
    )
    lines = envfile.read_lines(sim.sync_env)
    assert envfile.get_value(lines, "WCAPI_TURSO_AUTH_TOKEN") == "new-secret"
    assert envfile.get_value(lines, "WCAPI_TURSO_URL") == "libsql://wcmkt-demo.turso.io"


def test_parse_credential_strips_the_ends():
    assert settings.parse_credential("  abc123 \n") == "abc123"


@pytest.mark.parametrize("text", ["", "   "])
def test_parse_credential_rejects_blank(text: str):
    with pytest.raises(settings.SettingsError, match="can't be blank"):
        settings.parse_credential(text)


@pytest.mark.parametrize("text", ["abc def", "abc\ndef", "abc\rdef", "abc\tdef"])
def test_parse_credential_rejects_interior_whitespace(text: str):
    with pytest.raises(settings.SettingsError) as info:
        settings.parse_credential(text)
    assert str(info.value) == "The credential can't contain spaces or line breaks."
    assert "abc" not in str(info.value)


@pytest.mark.parametrize("text", ["nan", "inf", "-inf", "1e400"])
def test_load_forgiving_treats_non_finite_intervals_as_unreadable(sim: SimServer, text: str):
    envfile.write_lines(
        sim.sync_env,
        envfile.set_value(envfile.read_lines(sim.sync_env), "WCAPI_SYNC_INTERVAL_MINUTES", text),
    )
    with pytest.raises(settings.SettingsError, match="WCAPI_SYNC_INTERVAL_MINUTES"):
        settings.load(sim.api_env, sim.sync_env)
    view, bad = settings.load_forgiving(sim.api_env, sim.sync_env)
    assert bad == ("WCAPI_SYNC_INTERVAL_MINUTES",) and view.interval_minutes == 5


def test_load_forgiving_matches_load_when_nothing_is_wrong(sim: SimServer):
    view, bad = settings.load_forgiving(sim.api_env, sim.sync_env)
    assert view == settings.load(sim.api_env, sim.sync_env) and bad == ()


def test_load_forgiving_uses_defaults_for_unreadable_values(sim: SimServer):
    envfile.write_lines(
        sim.sync_env,
        envfile.set_value(envfile.read_lines(sim.sync_env), "WCAPI_SYNC_INTERVAL_MINUTES", "soon"),
    )
    envfile.write_lines(
        sim.api_env,
        envfile.set_value(envfile.read_lines(sim.api_env), "WCAPI_CORS_ALLOW_ORIGINS", "nope"),
    )
    with pytest.raises(settings.SettingsError):
        settings.load(sim.api_env, sim.sync_env)
    view, bad = settings.load_forgiving(sim.api_env, sim.sync_env)
    assert bad == ("WCAPI_SYNC_INTERVAL_MINUTES", "WCAPI_CORS_ALLOW_ORIGINS")
    assert view.interval_minutes == 5 and view.any_origin and view.origins == ()
    assert view.turso_url == "libsql://wcmkt-demo.turso.io" and view.credential_set


def test_edits_force_writes_a_key_even_when_the_value_is_unchanged(sim: SimServer):
    view, _ = settings.load_forgiving(sim.api_env, sim.sync_env)
    forced = settings.edits(
        view,
        sim.api_env,
        sim.sync_env,
        interval=5,
        any_origin=True,
        origins=(),
        credential=None,
        force=("WCAPI_SYNC_INTERVAL_MINUTES", "WCAPI_CORS_ALLOW_ORIGINS"),
    )
    assert [(e.key, e.value, e.unit) for e in forced] == [
        ("WCAPI_SYNC_INTERVAL_MINUTES", "5", SYNC_UNIT),
        ("WCAPI_CORS_ALLOW_ORIGINS", '["*"]', API_UNIT),
    ]
