"""A fake EVE SSO and ESI for the sign-in tests: issues real RS256 JWTs behind a mock transport."""

import base64
import json
import time
from functools import cache
from typing import Any

import httpx
import jwt
import jwt.algorithms
from cryptography.hazmat.primitives.asymmetric import rsa

EVE_CLIENT_ID = "eve-client-id"
EVE_CLIENT_SECRET = "eve-client-secret"
KID = "JWT-Signature-Key"

FRT = 99003581  # Fraternity., in the committed authorized-users.json
OUTSIDER_ALLIANCE = 99999999
ALICE_ID = 90000001
MALLORY_ID = 90000002


@cache
def rsa_key(name: str = "eve") -> rsa.RSAPrivateKey:
    """One key per name for the whole test run: generating a key takes a noticeable moment."""
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def jwk_for(key: rsa.RSAPrivateKey, kid: str) -> dict[str, Any]:
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    return {**jwk, "kid": kid, "alg": "RS256", "use": "sig"}


class FakeEve:
    def __init__(self) -> None:
        self.key = rsa_key()
        self.kid = KID
        # EVE authorization code -> (character ID, character name)
        self.codes: dict[str, tuple[int, str]] = {
            "alice-code": (ALICE_ID, "Alice Aura"),
            "mallory-code": (MALLORY_ID, "Mallory Outsider"),
        }
        # character ID -> alliance ID, or None for a corporation outside any alliance
        self.affiliations: dict[int, int | None] = {ALICE_ID: FRT, MALLORY_ID: OUTSIDER_ALLIANCE}
        self.sso_down = False
        self.esi_down = False
        self.esi_status = 200
        self.jwks_calls = 0
        self.token_calls = 0
        self.affiliation_calls = 0
        self.requests: list[httpx.Request] = []

    def access_token(
        self,
        character_id: int = ALICE_ID,
        name: str = "Alice Aura",
        *,
        aud: Any = None,
        iss: str = "https://login.eveonline.com",
        sub: str | None = None,
        expires_in: int = 1200,
        key: rsa.RSAPrivateKey | None = None,
        kid: str | None = None,
        scp: Any = "publicData",
    ) -> str:
        claims = {
            "scp": scp,
            "sub": sub or f"CHARACTER:EVE:{character_id}",
            "name": name,
            "aud": [EVE_CLIENT_ID, "EVE Online"] if aud is None else aud,
            "iss": iss,
            "exp": int(time.time()) + expires_in,
            "iat": int(time.time()),
        }
        return jwt.encode(
            claims, key or self.key, algorithm="RS256", headers={"kid": kid or self.kid}
        )

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url)
        if url == "https://login.eveonline.com/oauth/jwks":
            self.jwks_calls += 1
            if self.sso_down:
                return httpx.Response(503)
            return httpx.Response(200, json={"keys": [jwk_for(self.key, self.kid)]})
        if url == "https://login.eveonline.com/v2/oauth/token":
            self.token_calls += 1
            if self.sso_down:
                return httpx.Response(503)
            expected = base64.b64encode(f"{EVE_CLIENT_ID}:{EVE_CLIENT_SECRET}".encode()).decode()
            if request.headers.get("Authorization") != f"Basic {expected}":
                return httpx.Response(401, json={"error": "invalid_client"})
            form = dict(httpx.QueryParams(request.content.decode()))
            character = self.codes.get(form.get("code", ""))
            if form.get("grant_type") != "authorization_code" or character is None:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(
                200,
                json={
                    "access_token": self.access_token(*character),
                    "token_type": "Bearer",
                    "expires_in": 1199,
                    "refresh_token": "eve-refresh-token",
                },
            )
        if url == "https://esi.evetech.net/characters/affiliation":
            self.affiliation_calls += 1
            if self.esi_down:
                raise httpx.ConnectError("ESI is down", request=request)
            if self.esi_status != 200:
                return httpx.Response(self.esi_status, json={"error": "nope"})
            body = []
            for character_id in json.loads(request.content):
                entry = {"character_id": character_id, "corporation_id": 98000001}
                alliance_id = self.affiliations.get(character_id)
                if alliance_id is not None:
                    entry["alliance_id"] = alliance_id
                body.append(entry)
            return httpx.Response(200, json=body)
        return httpx.Response(404, json={"error": f"unexpected request to {url}"})

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


# --- driving wcapi's own sign-in endpoints -------------------------------------------------

import hashlib  # noqa: E402
import secrets  # noqa: E402
from pathlib import Path  # noqa: E402
from urllib.parse import parse_qs, urlparse  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402

from wcapi.config import Settings  # noqa: E402

SSO_KEY = "test-signing-key-" + "s" * 32
PUBLIC_URL = "http://localhost:8000"
ALLIANCES_FILE = Path(__file__).parents[1] / "authorized-users.json"
LOOPBACK = "http://127.0.0.1:53682/callback"


def sso_settings(database_url: str, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": database_url,
        "eve_client_id": EVE_CLIENT_ID,
        "eve_client_secret": EVE_CLIENT_SECRET,
        "public_url": PUBLIC_URL,
        "sso_signing_key": SSO_KEY,
        "authorized_alliances_file": str(ALLIANCES_FILE),
    }
    return Settings(**{**values, **overrides})


class Clock:
    """Real time plus an offset the test moves forward."""

    def __init__(self) -> None:
        self.offset = 0.0

    def __call__(self) -> float:
        return time.time() + self.offset

    def advance(self, seconds: float) -> None:
        self.offset += seconds


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).decode().rstrip("=")


def register(client: TestClient, redirect_uri: str = LOOPBACK, **metadata: Any) -> httpx.Response:
    body = {
        "redirect_uris": [redirect_uri],
        "client_name": "pytest",
        "token_endpoint_auth_method": "none",
        **metadata,
    }
    return client.post("/register", json=body)


def query(url: str) -> dict[str, str]:
    return {key: values[0] for key, values in parse_qs(urlparse(url).query).items()}


def authorize(
    client: TestClient,
    client_id: str,
    challenge: str,
    redirect_uri: str = LOOPBACK,
    state: str = "client-state",
) -> httpx.Response:
    return client.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": state,
        },
        follow_redirects=False,
    )


def callback(client: TestClient, eve_state: str, eve_code: str = "alice-code") -> httpx.Response:
    return client.get(
        "/callback", params={"code": eve_code, "state": eve_state}, follow_redirects=False
    )


def exchange(
    client: TestClient,
    client_id: str,
    code: str,
    verifier: str,
    redirect_uri: str = LOOPBACK,
    **extra: str,
) -> httpx.Response:
    return client.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": redirect_uri,
            **extra,
        },
    )


def refresh(client: TestClient, client_id: str, refresh_token: str) -> httpx.Response:
    return client.post(
        "/token",
        data={
            "grant_type": "refresh_token",
            "client_id": client_id,
            "refresh_token": refresh_token,
        },
    )


def get_code(
    client: TestClient, client_id: str, challenge: str, eve_code: str = "alice-code"
) -> str:
    """Run /authorize and /callback; return the authorization code sent to the client."""
    to_eve = authorize(client, client_id, challenge)
    assert to_eve.status_code == 302, to_eve.text
    back = callback(client, query(to_eve.headers["location"])["state"], eve_code)
    assert back.status_code == 302, back.text
    assert back.headers["location"].startswith(LOOPBACK)
    result = query(back.headers["location"])
    assert result["state"] == "client-state"
    return result["code"]


def sign_in(client: TestClient, eve_code: str = "alice-code") -> dict[str, Any]:
    """The whole flow a client runs. Returns the token response plus `client_id`."""
    client_id = register(client).json()["client_id"]
    verifier, challenge = pkce()
    code = get_code(client, client_id, challenge, eve_code)
    response = exchange(client, client_id, code, verifier)
    assert response.status_code == 200, response.text
    return {**response.json(), "client_id": client_id}


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# --- a live server, for clients that open real connections -----------------------------------

import socket  # noqa: E402
import threading  # noqa: E402
from collections.abc import Iterator  # noqa: E402
from contextlib import contextmanager  # noqa: E402
from dataclasses import dataclass  # noqa: E402

import uvicorn  # noqa: E402


@dataclass
class Live:
    url: str
    fake: FakeEve


@contextmanager
def live_server(replica_url: str) -> Iterator[Live]:
    """Run the API with sign-in on, against a fake EVE, on a free local port."""
    from wcapi.api.main import create_app

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    fake = FakeEve()
    app = create_app(sso_settings(replica_url, public_url=url), eve_transport=fake.transport)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline and thread.is_alive(), "server did not start"
        time.sleep(0.01)
    try:
        yield Live(url, fake)
    finally:
        server.should_exit = True
        thread.join(timeout=10)
