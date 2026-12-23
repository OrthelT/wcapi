"""EVE SSO sign-in through wcapi's own endpoints, against a fake EVE."""

import json
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError

from conftest import ALICE, API_TOKENS
from sso_util import (
    ALICE_ID,
    LOOPBACK,
    MALLORY_ID,
    PUBLIC_URL,
    SSO_KEY,
    Clock,
    FakeEve,
    authorize,
    bearer,
    callback,
    exchange,
    get_code,
    pkce,
    query,
    refresh,
    register,
    sign_in,
    sso_settings,
)
from wcapi.api.main import create_app
from wcapi.config import Settings

FRESHNESS = "/api/freshness"
HOUR = 3600
DAY = 24 * HOUR


@pytest.fixture
def fake() -> FakeEve:
    return FakeEve()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def client(replica_url: str, fake: FakeEve, clock: Clock) -> Iterator[TestClient]:
    settings = sso_settings(replica_url, api_tokens=API_TOKENS)
    with TestClient(create_app(settings, eve_transport=fake.transport, clock=clock)) as c:
        yield c


# --- discovery ------------------------------------------------------------------------------


def test_authorization_server_metadata(client: TestClient):
    meta = client.get("/.well-known/oauth-authorization-server").json()
    assert meta["issuer"].rstrip("/") == PUBLIC_URL
    assert meta["authorization_endpoint"] == f"{PUBLIC_URL}/authorize"
    assert meta["token_endpoint"] == f"{PUBLIC_URL}/token"
    assert meta["registration_endpoint"] == f"{PUBLIC_URL}/register"
    assert meta["code_challenge_methods_supported"] == ["S256"]
    assert "refresh_token" in meta["grant_types_supported"]


def test_mcp_resource_metadata_points_at_the_authorization_server(client: TestClient):
    meta = client.get("/.well-known/oauth-protected-resource/mcp").json()
    assert meta["resource"] == f"{PUBLIC_URL}/mcp"
    assert [s.rstrip("/") for s in meta["authorization_servers"]] == [PUBLIC_URL]


def test_mcp_401_tells_the_client_where_to_sign_in(client: TestClient):
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == (
        f'Bearer resource_metadata="{PUBLIC_URL}/.well-known/oauth-protected-resource/mcp"'
    )


def test_without_sso_settings_nothing_changes(replica_client: TestClient):
    for path in ("/authorize", "/callback", "/.well-known/oauth-authorization-server"):
        assert replica_client.get(path).status_code == 404
    assert replica_client.post("/register", json={}).status_code == 404
    assert replica_client.post("/token", data={}).status_code == 404
    assert replica_client.get(FRESHNESS, headers=ALICE).status_code == 200


# --- the whole flow -------------------------------------------------------------------------


def test_signed_in_character_can_use_rest_and_mcp(client: TestClient, fake: FakeEve):
    tokens = sign_in(client)
    assert tokens["token_type"] == "Bearer" and tokens["expires_in"] == HOUR
    auth = bearer(tokens["access_token"])

    assert client.get(FRESHNESS, headers=auth).status_code == 200
    assert client.get("/api/market/stats", headers=auth).status_code == 200  # MARKETS
    assert client.get("/api/doctrines", headers=auth).status_code == 200  # DOCTRINES
    r = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={**auth, "Accept": "application/json, text/event-stream"},
    )
    assert r.status_code == 200 and r.json()["result"]["tools"]
    assert fake.affiliation_calls == 1  # one alliance check for the sign-in, none per request


def test_authorize_sends_the_browser_to_eve(client: TestClient):
    client_id = register(client).json()["client_id"]
    to_eve = authorize(client, client_id, pkce()[1])
    assert to_eve.status_code == 302
    location = to_eve.headers["location"]
    assert location.startswith("https://login.eveonline.com/v2/oauth/authorize?")
    assert query(location)["redirect_uri"] == f"{PUBLIC_URL}/callback"
    assert query(location)["scope"] == "publicData"


def test_manual_tokens_keep_working_next_to_sso(client: TestClient):
    assert client.get(FRESHNESS, headers=ALICE).status_code == 200
    assert client.get(FRESHNESS, headers=bearer("made-up")).status_code == 401


def test_sign_in_is_logged_without_tokens(client: TestClient, caplog: pytest.LogCaptureFixture):
    with caplog.at_level(logging.INFO, logger="wcapi.sso"):
        tokens = sign_in(client)
    assert "Alice Aura" in caplog.text and str(ALICE_ID) in caplog.text
    assert tokens["access_token"] not in caplog.text
    assert tokens["refresh_token"] not in caplog.text


# --- who gets in ----------------------------------------------------------------------------


def start(client: TestClient) -> str:
    """Register and authorize; return the state wcapi sent through EVE."""
    client_id = register(client).json()["client_id"]
    return query(authorize(client, client_id, pkce()[1]).headers["location"])["state"]


def test_character_outside_the_authorized_alliances_is_refused(
    client: TestClient, caplog: pytest.LogCaptureFixture
):
    with caplog.at_level(logging.INFO, logger="wcapi.sso"):
        r = callback(client, start(client), "mallory-code")
    assert r.status_code == 403
    assert "location" not in r.headers
    assert "Mallory Outsider" in r.text
    assert str(MALLORY_ID) in caplog.text


def test_character_in_no_alliance_is_refused(client: TestClient, fake: FakeEve):
    fake.affiliations[ALICE_ID] = None
    r = callback(client, start(client))
    assert r.status_code == 403 and "location" not in r.headers


def test_refusal_page_escapes_the_character_name(client: TestClient, fake: FakeEve):
    fake.codes["mallory-code"] = (MALLORY_ID, "<script>alert(1)</script>")
    r = callback(client, start(client), "mallory-code")
    assert r.status_code == 403
    assert "<script>" not in r.text and "&lt;script&gt;" in r.text


def test_refusal_page_offers_another_character(client: TestClient):
    r = callback(client, start(client), "mallory-code")
    link = r.text.split('href="')[1].split('"')[0].replace("&amp;", "&")
    assert link.startswith("https://login.eveonline.com/v2/oauth/authorize?")
    # The fresh link carries a state wcapi accepts, so a second character can finish the flow.
    again = callback(client, query(link)["state"], "alice-code")
    assert again.status_code == 302 and again.headers["location"].startswith(LOOPBACK)


@pytest.mark.parametrize("state", ["", "garbage", "a.b.c"])
def test_callback_rejects_a_state_wcapi_did_not_issue(
    client: TestClient, fake: FakeEve, state: str
):
    r = callback(client, state)
    assert r.status_code == 400 and "location" not in r.headers
    assert fake.token_calls == 0  # EVE is not contacted for a forged state


def test_callback_rejects_an_expired_state(client: TestClient, clock: Clock):
    state = start(client)
    clock.advance(11 * 60)
    assert callback(client, state).status_code == 400


def test_callback_without_a_code_explains_the_sign_in_was_not_completed(client: TestClient):
    r = client.get("/callback", params={"error": "access_denied", "state": start(client)})
    assert r.status_code == 400 and "not completed" in r.text


def test_callback_with_a_code_eve_rejects(client: TestClient):
    r = callback(client, start(client), "made-up-code")
    assert r.status_code == 400 and "location" not in r.headers


def test_callback_when_eve_or_esi_is_down(client: TestClient, fake: FakeEve):
    fake.esi_down = True
    r = callback(client, start(client))
    assert r.status_code == 502 and "location" not in r.headers
    fake.esi_down, fake.sso_down = False, True
    assert callback(client, start(client)).status_code == 502


# --- which redirect addresses a client may register ---------------------------------------


@pytest.mark.parametrize(
    "redirect_uri",
    [
        "http://127.0.0.1:53682/callback",
        "http://localhost:8765/oauth/callback",
        "http://[::1]:9000/cb",
        "https://claude.ai/api/mcp/auth_callback",
        "https://claude.com/api/mcp/auth_callback",
        "https://chatgpt.com/connector_platform_oauth_redirect",
        "https://antigravity.google/oauth-callback",
        "https://antigravity.google.com/oauth/callback",
    ],
)
def test_localhost_and_listed_redirects_can_register(client: TestClient, redirect_uri: str):
    r = register(client, redirect_uri)
    assert r.status_code == 201, r.text
    assert r.json()["client_id"]


@pytest.mark.parametrize(
    "redirect_uri",
    [
        "https://evil.example/callback",
        "http://evil.example/callback",
        "https://localhost/callback",  # only plain-http loopback is the local-app case
        "http://localhost@evil.example/callback",
        "http://127.0.0.1.evil.example/callback",
        "http://localhost.evil.example/callback",
        "https://claude.ai/api/mcp/auth_callback/../../evil",
        "https://claude.ai.evil.example/api/mcp/auth_callback",
        "evil://callback",
    ],
)
def test_other_redirects_cannot_register(client: TestClient, redirect_uri: str):
    r = register(client, redirect_uri)
    assert r.status_code == 400, r.text
    assert r.json()["error"] == "invalid_redirect_uri"


def test_one_unlisted_redirect_refuses_the_whole_registration(client: TestClient):
    r = client.post(
        "/register",
        json={
            "redirect_uris": [LOOPBACK, "https://evil.example/callback"],
            "token_endpoint_auth_method": "none",
        },
    )
    assert r.status_code == 400


def test_allowlist_setting_adds_a_redirect(replica_url: str, fake: FakeEve):
    listed = "https://chatgpt.com/connector/oauth/abc123"
    settings = sso_settings(replica_url, sso_redirect_allowlist=[listed])
    with TestClient(create_app(settings, eve_transport=fake.transport)) as c:
        assert register(c, listed).status_code == 201
        assert register(c, LOOPBACK).status_code == 201
        # The setting replaces the default list.
        assert register(c, "https://claude.ai/api/mcp/auth_callback").status_code == 400


def test_client_registered_before_its_redirect_was_delisted_stops_working(
    replica_url: str, fake: FakeEve
):
    listed = "https://claude.ai/api/mcp/auth_callback"
    with TestClient(create_app(sso_settings(replica_url), eve_transport=fake.transport)) as c:
        client_id = register(c, listed).json()["client_id"]
    narrowed = sso_settings(replica_url, sso_redirect_allowlist=[])
    with TestClient(create_app(narrowed, eve_transport=fake.transport)) as c:
        r = authorize(c, client_id, pkce()[1], redirect_uri=listed)
        assert r.status_code == 400


# --- /authorize ----------------------------------------------------------------------------


def test_authorize_rejects_an_unknown_or_altered_client(client: TestClient):
    client_id = register(client).json()["client_id"]
    for bad in ("made-up", client_id[:-2] + ("AA" if not client_id.endswith("AA") else "BB")):
        r = authorize(client, bad, pkce()[1])
        assert r.status_code == 400 and "location" not in r.headers


def test_authorize_rejects_a_redirect_the_client_did_not_register(client: TestClient):
    client_id = register(client).json()["client_id"]
    r = authorize(client, client_id, pkce()[1], redirect_uri="http://127.0.0.1:1/other")
    assert r.status_code == 400 and "location" not in r.headers


def test_authorize_requires_pkce(client: TestClient):
    client_id = register(client).json()["client_id"]
    r = client.get(
        "/authorize",
        params={"response_type": "code", "client_id": client_id, "redirect_uri": LOOPBACK},
        follow_redirects=False,
    )
    assert "login.eveonline.com" not in r.headers.get("location", "")


# --- /token: authorization code -----------------------------------------------------------


def test_wrong_pkce_verifier_gets_no_token(client: TestClient):
    client_id = register(client).json()["client_id"]
    code = get_code(client, client_id, pkce()[1])
    r = exchange(client, client_id, code, "the-wrong-verifier" * 3)
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


def test_code_issued_to_one_client_fails_for_another(client: TestClient):
    first = register(client).json()["client_id"]
    second = register(client, "http://127.0.0.1:40000/callback").json()["client_id"]
    verifier, challenge = pkce()
    code = get_code(client, first, challenge)
    r = exchange(client, second, code, verifier, redirect_uri="http://127.0.0.1:40000/callback")
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


def test_code_expires_after_two_minutes(client: TestClient, clock: Clock):
    client_id = register(client).json()["client_id"]
    verifier, challenge = pkce()
    code = get_code(client, client_id, challenge)
    clock.advance(121)
    r = exchange(client, client_id, code, verifier)
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


def test_made_up_code_gets_no_token(client: TestClient):
    client_id = register(client).json()["client_id"]
    r = exchange(client, client_id, "made-up", pkce()[0])
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


def test_client_registered_with_a_secret_must_send_it(client: TestClient):
    reg = register(client, token_endpoint_auth_method="client_secret_post").json()
    assert reg["client_secret"]
    verifier, challenge = pkce()
    code = get_code(client, reg["client_id"], challenge)
    assert exchange(client, reg["client_id"], code, verifier).status_code == 401
    wrong = exchange(client, reg["client_id"], code, verifier, client_secret="wrong")
    assert wrong.status_code == 401
    ok = exchange(client, reg["client_id"], code, verifier, client_secret=reg["client_secret"])
    assert ok.status_code == 200, ok.text


# --- tokens --------------------------------------------------------------------------------


def test_access_token_expires_after_an_hour(client: TestClient, clock: Clock):
    auth = bearer(sign_in(client)["access_token"])
    clock.advance(HOUR - 60)
    assert client.get(FRESHNESS, headers=auth).status_code == 200
    clock.advance(120)
    assert client.get(FRESHNESS, headers=auth).status_code == 401


def test_only_an_access_token_opens_the_api(client: TestClient):
    client_id = register(client).json()["client_id"]
    verifier, challenge = pkce()
    code = get_code(client, client_id, challenge)
    assert client.get(FRESHNESS, headers=bearer(code)).status_code == 401
    assert client.get(FRESHNESS, headers=bearer(client_id)).status_code == 401
    tokens = exchange(client, client_id, code, verifier).json()
    assert client.get(FRESHNESS, headers=bearer(tokens["refresh_token"])).status_code == 401
    assert client.get(FRESHNESS, headers=bearer(tokens["access_token"])).status_code == 200
    # ...and an access token is not a refresh token.
    assert refresh(client, client_id, tokens["access_token"]).status_code == 400


def test_token_from_a_server_with_another_key_is_rejected(
    client: TestClient, replica_url: str, fake: FakeEve
):
    other = sso_settings(replica_url, sso_signing_key="another-signing-key-" + "o" * 32)
    with TestClient(create_app(other, eve_transport=fake.transport)) as c:
        foreign = sign_in(c)
    assert client.get(FRESHNESS, headers=bearer(foreign["access_token"])).status_code == 401
    own = register(client).json()["client_id"]
    assert refresh(client, own, foreign["refresh_token"]).status_code == 400


def test_removing_an_alliance_from_the_list_ends_access(
    client: TestClient, replica_url: str, fake: FakeEve, tmp_path: Path
):
    tokens = sign_in(client)
    without_frt = tmp_path / "authorized-users.json"
    without_frt.write_text(json.dumps({"authorized-alliances": [{"1727758877": "NC."}]}))
    settings = sso_settings(replica_url, authorized_alliances_file=str(without_frt))
    with TestClient(create_app(settings, eve_transport=fake.transport)) as c:
        assert c.get(FRESHNESS, headers=bearer(tokens["access_token"])).status_code == 401
        r = refresh(c, tokens["client_id"], tokens["refresh_token"])
        assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


# --- refresh -------------------------------------------------------------------------------


def test_refresh_gives_a_working_token_and_checks_the_alliance_again(
    client: TestClient, fake: FakeEve, clock: Clock
):
    tokens = sign_in(client)
    clock.advance(2 * HOUR)
    assert client.get(FRESHNESS, headers=bearer(tokens["access_token"])).status_code == 401

    r = refresh(client, tokens["client_id"], tokens["refresh_token"])
    assert r.status_code == 200, r.text
    fresh = r.json()
    assert fake.affiliation_calls == 2
    assert client.get(FRESHNESS, headers=bearer(fresh["access_token"])).status_code == 200
    # The new refresh token works in turn, so an active client stays signed in.
    clock.advance(29 * DAY)
    assert refresh(client, tokens["client_id"], fresh["refresh_token"]).status_code == 200


def test_character_who_left_the_alliance_cannot_refresh(client: TestClient, fake: FakeEve):
    tokens = sign_in(client)
    fake.affiliations[ALICE_ID] = 99999999
    r = refresh(client, tokens["client_id"], tokens["refresh_token"])
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


def test_refresh_token_expires_after_thirty_days(client: TestClient, clock: Clock):
    tokens = sign_in(client)
    clock.advance(30 * DAY + 60)
    r = refresh(client, tokens["client_id"], tokens["refresh_token"])
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


def test_refresh_token_belongs_to_the_client_it_was_issued_to(client: TestClient):
    tokens = sign_in(client)
    other = register(client, "http://127.0.0.1:40000/callback").json()["client_id"]
    r = refresh(client, other, tokens["refresh_token"])
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


def test_refresh_survives_a_short_esi_outage_but_not_a_long_one(
    client: TestClient, fake: FakeEve, clock: Clock
):
    """ESI goes down daily. A client refreshing then keeps the alliance ESI last confirmed,
    for up to 24 hours counted from that confirmation, not from each refresh."""
    tokens = sign_in(client)
    fake.esi_down = True

    clock.advance(2 * HOUR)
    first = refresh(client, tokens["client_id"], tokens["refresh_token"])
    assert first.status_code == 200, first.text
    assert client.get(FRESHNESS, headers=bearer(first.json()["access_token"])).status_code == 200

    clock.advance(23 * HOUR)  # 25 hours since ESI confirmed the alliance
    second = refresh(client, tokens["client_id"], first.json()["refresh_token"])
    assert second.status_code == 400 and second.json()["error"] == "invalid_grant"

    fake.esi_down = False
    third = refresh(client, tokens["client_id"], first.json()["refresh_token"])
    assert third.status_code == 200


def test_esi_grace_hours_sets_how_long_a_refresh_survives_an_esi_outage(
    replica_url: str, fake: FakeEve, clock: Clock
):
    settings = sso_settings(replica_url, api_tokens=API_TOKENS, esi_grace_hours=2)
    with TestClient(create_app(settings, eve_transport=fake.transport, clock=clock)) as client:
        tokens = sign_in(client)
        fake.esi_down = True

        clock.advance(1 * HOUR)
        first = refresh(client, tokens["client_id"], tokens["refresh_token"])
        assert first.status_code == 200, first.text

        clock.advance(2 * HOUR)  # 3 hours since ESI confirmed the alliance
        second = refresh(client, tokens["client_id"], first.json()["refresh_token"])
        assert second.status_code == 400 and second.json()["error"] == "invalid_grant"


def test_esi_grace_hours_cannot_be_negative():
    with pytest.raises(ValidationError):
        Settings(esi_grace_hours=-1)


# --- settings ------------------------------------------------------------------------------


def test_sso_is_off_by_default():
    assert Settings().sso_enabled is False


def test_blank_sso_values_count_as_not_set(monkeypatch: pytest.MonkeyPatch):
    for name in ("EVE_CLIENT_ID", "EVE_CLIENT_SECRET", "PUBLIC_URL", "SSO_SIGNING_KEY"):
        monkeypatch.setenv(f"WCAPI_{name}", "")
    assert Settings().sso_enabled is False


def test_sso_settings_load_from_environment(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("WCAPI_EVE_CLIENT_ID", "id")
    monkeypatch.setenv("WCAPI_EVE_CLIENT_SECRET", "secret")
    monkeypatch.setenv("WCAPI_PUBLIC_URL", "https://api.example.org/")
    monkeypatch.setenv("WCAPI_SSO_SIGNING_KEY", SSO_KEY)
    monkeypatch.setenv("WCAPI_SSO_REDIRECT_ALLOWLIST", '["https://a.example/cb"]')
    settings = Settings()
    assert settings.sso_enabled
    assert settings.public_url == "https://api.example.org"
    assert settings.sso_redirect_allowlist == ["https://a.example/cb"]


def test_partly_configured_sso_stops_the_api_and_names_what_is_missing(replica_url: str):
    settings = Settings(
        database_url=replica_url,
        eve_client_id="id",
        eve_client_secret=SecretStr("top-secret-value"),
        public_url=PUBLIC_URL,
    )
    with pytest.raises(ValueError, match="WCAPI_SSO_SIGNING_KEY") as excinfo:
        create_app(settings)
    assert "top-secret-value" not in str(excinfo.value)


def test_bad_sso_settings_still_load_so_wcapi_sync_keeps_running(
    monkeypatch: pytest.MonkeyPatch,
):
    """wcapi-sync reads the API's settings file but never uses the sign-in settings."""
    monkeypatch.setenv("WCAPI_EVE_CLIENT_ID", "id")
    monkeypatch.setenv("WCAPI_PUBLIC_URL", "api.example.org")
    monkeypatch.setenv("WCAPI_SSO_SIGNING_KEY", "too-short-key")
    assert Settings().sso_enabled is False


def test_short_signing_key_is_rejected():
    with pytest.raises(ValueError, match="32 characters") as excinfo:
        sso_settings("sqlite://", sso_signing_key="too-short-key").check_sso()
    assert "too-short-key" not in str(excinfo.value)


@pytest.mark.parametrize(
    "url", ["http://api.example.org", "https://api.example.org/base", "api.example.org", "ftp://x"]
)
def test_public_url_must_be_a_plain_https_address(url: str):
    with pytest.raises(ValueError, match="WCAPI_PUBLIC_URL"):
        sso_settings("sqlite://", public_url=url).check_sso()


def test_unusable_alliance_file_stops_startup(replica_url: str, tmp_path: Path):
    settings = sso_settings(replica_url, authorized_alliances_file=str(tmp_path / "missing.json"))
    with pytest.raises(ValueError, match="does not exist"):
        create_app(settings)


def test_startup_does_not_warn_about_empty_tokens_when_sso_is_on(
    replica_url: str, fake: FakeEve, caplog: pytest.LogCaptureFixture
):
    with TestClient(create_app(sso_settings(replica_url), eve_transport=fake.transport)):
        pass
    assert "every request will get 401" not in caplog.text
    assert "EVE SSO sign-in is on for 8 alliances" in caplog.text


# --- hosted clients confirm before EVE ------------------------------------------------------

CLAUDE = "https://claude.ai/api/mcp/auth_callback"
SAME_SITE = {"Origin": PUBLIC_URL}


def start_hosted(client: TestClient, challenge: str, **metadata: str) -> tuple[str, str]:
    """Register a claude.ai client and call /authorize. Returns (client ID, consent request)."""
    client_id = register(client, CLAUDE, **metadata).json()["client_id"]
    to_consent = authorize(client, client_id, challenge, redirect_uri=CLAUDE)
    assert to_consent.status_code == 302
    assert to_consent.headers["location"].startswith(f"{PUBLIC_URL}/consent?")
    return client_id, query(to_consent.headers["location"])["request"]


def approve(client: TestClient, request: str, headers: dict[str, str] = SAME_SITE):
    return client.post(
        "/consent", data={"request": request}, headers=headers, follow_redirects=False
    )


def test_local_client_goes_straight_to_eve(client: TestClient):
    client_id = register(client).json()["client_id"]
    location = authorize(client, client_id, pkce()[1]).headers["location"]
    assert location.startswith("https://login.eveonline.com/")


def test_hosted_client_shows_which_site_gets_access_before_eve(client: TestClient):
    """A link to /authorize can be sent to anyone. For a client that is not on the user's own
    machine, the user sees which site will be signed in before EVE asks for approval."""
    verifier, challenge = pkce()
    client_id, request = start_hosted(client, challenge, client_name="Claude <b>web</b>")

    page = client.get("/consent", params={"request": request})
    assert page.status_code == 200
    assert "claude.ai" in page.text
    assert "<b>web</b>" not in page.text and "Claude &lt;b&gt;web&lt;/b&gt;" in page.text
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert '<form method="post" action="/consent">' in page.text
    # With no-referrer, a real browser submits this form with "Origin: null" and gets a 403.
    # The test client sends whatever Origin it is given, so check the header itself.
    assert page.headers["referrer-policy"] == "same-origin"
    assert "login.eveonline.com" not in page.text  # EVE is reached only by approving

    approved = approve(client, request)
    assert approved.status_code == 303
    to_eve = approved.headers["location"]
    assert to_eve.startswith("https://login.eveonline.com/v2/oauth/authorize?")
    cookie = approved.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie

    back = callback(client, query(to_eve)["state"])
    assert back.status_code == 302 and back.headers["location"].startswith(CLAUDE + "?")
    code = query(back.headers["location"])["code"]
    tokens = exchange(client, client_id, code, verifier, redirect_uri=CLAUDE)
    assert tokens.status_code == 200, tokens.text
    assert client.get(FRESHNESS, headers=bearer(tokens.json()["access_token"])).status_code == 200


def test_hosted_sign_in_fails_in_a_browser_that_did_not_approve(client: TestClient, fake: FakeEve):
    """The attack the approval page exists for: someone starts a hosted sign-in, builds the EVE
    address from it and sends that to an alliance member, who never sees wcapi's page."""
    _, request = start_hosted(client, pkce()[1])

    victim = callback(client, request)  # the state is valid; only the approval is missing

    assert victim.status_code == 400 and "location" not in victim.headers
    assert fake.token_calls == 0


def test_approving_one_hosted_sign_in_does_not_approve_another(client: TestClient):
    _, mine = start_hosted(client, pkce()[1])
    _, someone_elses = start_hosted(client, pkce()[1])
    assert approve(client, mine).status_code == 303

    r = callback(client, someone_elses)

    assert r.status_code == 400 and "location" not in r.headers


@pytest.mark.parametrize("headers", [{}, {"Origin": "https://evil.example"}, {"Origin": "null"}])
def test_approval_must_come_from_wcapis_own_page(client: TestClient, headers: dict[str, str]):
    """Another site can make a browser POST here, but not with wcapi's origin."""
    _, request = start_hosted(client, pkce()[1])
    r = approve(client, request, headers)
    assert r.status_code == 403
    assert "set-cookie" not in r.headers and "location" not in r.headers


def test_hosted_sign_in_can_retry_with_another_character(client: TestClient):
    _, request = start_hosted(client, pkce()[1])
    to_eve = approve(client, request).headers["location"]
    refused = callback(client, query(to_eve)["state"], "mallory-code")
    assert refused.status_code == 403
    link = refused.text.split('href="')[1].split('"')[0].replace("&amp;", "&")

    again = callback(client, query(link)["state"], "alice-code")

    assert again.status_code == 302 and again.headers["location"].startswith(CLAUDE + "?")


@pytest.mark.parametrize("request_value", ["", "garbage"])
def test_consent_rejects_a_request_wcapi_did_not_issue(client: TestClient, request_value: str):
    page = client.get("/consent", params={"request": request_value})
    assert page.status_code == 400 and "<form" not in page.text
    r = approve(client, request_value)
    assert r.status_code == 400 and "location" not in r.headers


def test_production_approval_cookie_cannot_be_set_by_another_host(replica_url: str, fake: FakeEve):
    """On https the cookie carries the __Host- prefix, which browsers accept only from this
    exact host, over https, and never from a sibling subdomain."""
    settings = sso_settings(replica_url, public_url="https://api.example.org")
    with TestClient(create_app(settings, eve_transport=fake.transport)) as c:
        client_id = register(c, CLAUDE).json()["client_id"]
        to_consent = authorize(c, client_id, pkce()[1], redirect_uri=CLAUDE)
        request = query(to_consent.headers["location"])["request"]
        approved = approve(c, request, {"Origin": "https://api.example.org"})
    assert approved.status_code == 303
    cookie = approved.headers["set-cookie"]
    assert cookie.startswith("__Host-wcapi-consent=")
    assert "Secure" in cookie and "Path=/" in cookie and "Domain" not in cookie


# --- review findings --------------------------------------------------------------------------


def test_each_registration_gets_its_own_client_id_and_secret(client: TestClient):
    """Otherwise anyone registering the same details would learn another client's secret."""
    first = register(client, token_endpoint_auth_method="client_secret_post").json()
    second = register(client, token_endpoint_auth_method="client_secret_post").json()
    assert first["client_id"] != second["client_id"]
    assert first["client_secret"] != second["client_secret"]


def test_refresh_token_cannot_be_used_by_a_client_registered_with_the_same_details(
    client: TestClient,
):
    tokens = sign_in(client)
    twin = register(client).json()["client_id"]  # same redirect, name and auth method
    r = refresh(client, twin, tokens["refresh_token"])
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


@pytest.mark.parametrize("status", [400, 401, 403])
def test_esi_refusing_the_server_is_an_outage_not_a_missing_alliance(
    client: TestClient, fake: FakeEve, status: int
):
    """ESI answers 4xx when it blocks the server (address, user agent, compatibility date).
    That says nothing about the character: nobody may be signed out because of it."""
    tokens = sign_in(client)
    fake.esi_status = status

    r = refresh(client, tokens["client_id"], tokens["refresh_token"])
    assert r.status_code == 200, r.text  # within the 24-hour grace

    new_sign_in = callback(client, start(client))
    assert new_sign_in.status_code == 502 and "No access" not in new_sign_in.text
