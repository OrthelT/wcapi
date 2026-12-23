"""EVE sign-in on the interactive docs page. Swagger UI runs the sign-in in the browser; these
tests make the same requests it does."""

import re
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from conftest import ALICE, API_TOKENS
from sso_util import (
    EVE_CLIENT_ID,
    EVE_CLIENT_SECRET,
    SSO_KEY,
    FakeEve,
    authorize,
    bearer,
    callback,
    exchange,
    pkce,
    query,
    register,
    sso_settings,
)
from wcapi.api.main import create_app
from wcapi.api.openapi import SPEC_PATH, render
from wcapi.sso.provider import DOCS_CLIENT_ID

# Not loopback: a loopback address skips /consent anyway, which would hide a broken docs client.
SERVER = "https://api.example.org"
REDIRECT = f"{SERVER}/docs/oauth2-redirect"
FRESHNESS = "/api/freshness"


@pytest.fixture
def client(replica_url: str) -> Iterator[TestClient]:
    settings = sso_settings(replica_url, public_url=SERVER, api_tokens=API_TOKENS)
    with TestClient(create_app(settings, eve_transport=FakeEve().transport)) as c:
        yield c


def test_docs_page_is_set_up_for_the_built_in_client(client: TestClient):
    r = client.get("/docs")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert f'clientId: "{DOCS_CLIENT_ID}"' in r.text
    assert "usePkceWithAuthorizationCodeGrant: true" in r.text
    assert 'window.location.origin + "/docs/oauth2-redirect"' in r.text
    assert "swaggerUIRedirectOauth2" in client.get("/docs/oauth2-redirect").text


def test_docs_page_shows_the_eve_login_button(client: TestClient):
    src = re.search(r'src: "(/docs/[^"]+\.png)"', client.get("/docs").text)
    assert src
    image = client.get(src[1])
    assert image.status_code == 200 and image.headers["content-type"] == "image/png"


def test_docs_page_loads_only_fixed_versions_of_swagger_ui(client: TestClient):
    """The script handles the user's access token, and the page depends on its internals."""
    page = client.get("/docs").text
    versions = re.findall(r"swagger-ui-dist@([^/]+)/", page)
    assert len(versions) == 2 and len(set(versions)) == 1
    assert re.fullmatch(r"\d+\.\d+\.\d+", versions[0])
    assert page.count('integrity="sha384-') == 2


def test_docs_page_takes_a_pasted_token_when_sign_in_is_off(replica_client: TestClient):
    page = replica_client.get("/docs")
    assert page.status_code == 200 and "SwaggerUIBundle" in page.text
    assert DOCS_CLIENT_ID not in page.text


def test_spec_offers_only_eve_sign_in(client: TestClient):
    client.get("/openapi.json")
    spec = client.get("/openapi.json").json()  # twice: the spec is extended only once
    schemes = spec["components"]["securitySchemes"]
    assert list(schemes) == ["EveSignIn"]
    flow = schemes["EveSignIn"]["flows"]["authorizationCode"]
    assert flow["authorizationUrl"] == f"{SERVER}/authorize"
    assert flow["tokenUrl"] == f"{SERVER}/token"
    for path, operations in spec["paths"].items():
        assert operations["get"]["security"] == [{"EveSignIn": []}], path


def test_spec_has_no_eve_sign_in_when_it_is_off(replica_client: TestClient):
    spec = replica_client.get("/openapi.json").json()
    assert list(spec["components"]["securitySchemes"]) == ["HTTPBearer"]
    assert spec["paths"][FRESHNESS]["get"]["security"] == [{"HTTPBearer": []}]


def test_committed_spec_does_not_depend_on_local_sign_in_settings(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("WCAPI_EVE_CLIENT_ID", EVE_CLIENT_ID)
    monkeypatch.setenv("WCAPI_EVE_CLIENT_SECRET", EVE_CLIENT_SECRET)
    monkeypatch.setenv("WCAPI_PUBLIC_URL", SERVER)
    monkeypatch.setenv("WCAPI_SSO_SIGNING_KEY", SSO_KEY)
    assert render() == SPEC_PATH.read_text()


def test_docs_page_sign_in(client: TestClient):
    verifier, challenge = pkce()
    to_eve = authorize(client, DOCS_CLIENT_ID, challenge, redirect_uri=REDIRECT)
    assert to_eve.status_code == 302
    # Straight to EVE: no other site receives this sign-in, so /consent has nothing to name.
    assert to_eve.headers["location"].startswith("https://login.eveonline.com/")

    back = callback(client, query(to_eve.headers["location"])["state"])
    assert back.status_code == 302
    assert back.headers["location"].startswith(REDIRECT + "?")
    result = query(back.headers["location"])
    assert result["state"] == "client-state"

    tokens = exchange(
        client, DOCS_CLIENT_ID, result["code"], verifier, redirect_uri=REDIRECT, client_secret=""
    )
    assert tokens.status_code == 200, tokens.text
    assert client.get(FRESHNESS, headers=bearer(tokens.json()["access_token"])).status_code == 200
    assert client.get(FRESHNESS, headers=ALICE).status_code == 200


def test_docs_authorization_code_needs_the_pkce_verifier(client: TestClient):
    """The docs client has no secret and its client ID is public."""
    to_eve = authorize(client, DOCS_CLIENT_ID, pkce()[1], redirect_uri=REDIRECT)
    back = callback(client, query(to_eve.headers["location"])["state"])
    code = query(back.headers["location"])["code"]
    r = exchange(client, DOCS_CLIENT_ID, code, pkce()[0], redirect_uri=REDIRECT)
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


@pytest.mark.parametrize(
    "redirect_uri",
    [
        "https://evil.example/docs/oauth2-redirect",
        f"{SERVER}/docs",
        "http://127.0.0.1:53682/callback",
        "https://claude.ai/api/mcp/auth_callback",
    ],
)
def test_docs_client_sends_a_sign_in_only_to_the_docs_page(client: TestClient, redirect_uri: str):
    r = authorize(client, DOCS_CLIENT_ID, pkce()[1], redirect_uri=redirect_uri)
    assert r.status_code == 400 and "location" not in r.headers


def test_no_other_client_can_register_the_docs_page_address(client: TestClient):
    assert register(client, REDIRECT).status_code == 400
