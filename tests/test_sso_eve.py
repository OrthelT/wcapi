import base64
import hashlib
import hmac
import json
from collections.abc import AsyncIterator
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from cryptography.hazmat.primitives import serialization

from sso_util import ALICE_ID, EVE_CLIENT_ID, EVE_CLIENT_SECRET, FRT, MALLORY_ID, FakeEve, rsa_key
from wcapi.sso.eve import Character, EveClient, EveError, EveUnavailable

CALLBACK = "http://localhost:8000/callback"


@pytest.fixture
def fake() -> FakeEve:
    return FakeEve()


@pytest.fixture
async def eve(fake: FakeEve) -> AsyncIterator[EveClient]:
    client = EveClient(
        client_id=EVE_CLIENT_ID,
        client_secret=EVE_CLIENT_SECRET,
        callback_url=CALLBACK,
        transport=fake.transport,
    )
    yield client
    await client.aclose()


def test_authorize_url_asks_eve_for_public_data_only(eve: EveClient):
    url = urlparse(eve.authorize_url("signed-state"))
    assert f"{url.scheme}://{url.netloc}{url.path}" == (
        "https://login.eveonline.com/v2/oauth/authorize"
    )
    assert parse_qs(url.query) == {
        "response_type": ["code"],
        "redirect_uri": [CALLBACK],
        "client_id": [EVE_CLIENT_ID],
        "scope": ["publicData"],
        "state": ["signed-state"],
    }


async def test_exchange_code_returns_the_character(eve: EveClient):
    assert await eve.exchange_code("alice-code") == Character(ALICE_ID, "Alice Aura")


async def test_exchange_code_rejects_a_code_eve_does_not_know(eve: EveClient):
    with pytest.raises(EveError) as excinfo:
        await eve.exchange_code("made-up")
    assert not isinstance(excinfo.value, EveUnavailable)


async def test_exchange_code_reports_eve_being_down(eve: EveClient, fake: FakeEve):
    fake.sso_down = True
    with pytest.raises(EveUnavailable):
        await eve.exchange_code("alice-code")


async def test_valid_token_gives_character_id_and_name(eve: EveClient, fake: FakeEve):
    token = fake.access_token(2116257395, "Orthel Toralen")
    assert await eve.validate_access_token(token) == Character(2116257395, "Orthel Toralen")


async def test_token_with_bare_hostname_issuer_is_accepted(eve: EveClient, fake: FakeEve):
    """EVE has issued both forms of the issuer."""
    token = fake.access_token(iss="login.eveonline.com")
    assert (await eve.validate_access_token(token)).character_id == ALICE_ID


@pytest.mark.parametrize(
    "overrides",
    [
        {"aud": ["someone-elses-client", "EVE Online"]},  # issued to another application
        {"aud": [EVE_CLIENT_ID]},  # not an EVE Online token
        {"iss": "https://login.evil.example"},
        {"expires_in": -60},
        {"sub": "CORPORATION:EVE:98000001"},
        {"sub": "CHARACTER:EVE:not-a-number"},
        {"sub": "garbage"},
        {"key": rsa_key("attacker")},  # right key ID, wrong key
        {"kid": "unknown-key"},
    ],
)
async def test_invalid_token_is_rejected(eve: EveClient, fake: FakeEve, overrides: dict):
    with pytest.raises(EveError):
        await eve.validate_access_token(fake.access_token(**overrides))


def hs256_signed_with_public_key(fake: FakeEve, claims: dict) -> str:
    """The classic forgery: an HS256 token whose secret is the RSA public key, which everyone
    has. PyJWT refuses to build one, so this signs it by hand."""
    public_pem = fake.key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )

    def b64(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).decode().rstrip("=")

    header = b64(json.dumps({"alg": "HS256", "typ": "JWT", "kid": fake.kid}).encode())
    signing_input = f"{header}.{b64(json.dumps(claims).encode())}"
    signature = hmac.new(public_pem, signing_input.encode(), hashlib.sha256).digest()
    return f"{signing_input}.{b64(signature)}"


async def test_token_not_signed_with_eves_private_key_is_rejected(eve: EveClient, fake: FakeEve):
    claims = jwt.decode(fake.access_token(), options={"verify_signature": False})
    for forged in (
        hs256_signed_with_public_key(fake, claims),
        jwt.encode(claims, "x" * 32, algorithm="HS256", headers={"kid": fake.kid}),
        jwt.encode(claims, "", algorithm="none", headers={"kid": fake.kid}),
        "not-a-jwt",
    ):
        with pytest.raises(EveError):
            await eve.validate_access_token(forged)


async def test_signing_keys_are_fetched_once_and_refetched_on_rotation(
    eve: EveClient, fake: FakeEve
):
    await eve.validate_access_token(fake.access_token())
    await eve.validate_access_token(fake.access_token())
    assert fake.jwks_calls == 1

    fake.key, fake.kid = rsa_key("rotated"), "rotated-key"
    assert (await eve.validate_access_token(fake.access_token())).character_id == ALICE_ID
    assert fake.jwks_calls == 2


async def test_alliance_of_asks_esi(eve: EveClient, fake: FakeEve):
    assert await eve.alliance_of(ALICE_ID) == FRT
    request = fake.requests[-1]
    assert request.method == "POST" and request.content == f"[{ALICE_ID}]".encode()
    assert request.headers["X-Compatibility-Date"]


async def test_character_outside_any_alliance_has_none(eve: EveClient, fake: FakeEve):
    fake.affiliations[MALLORY_ID] = None
    assert await eve.alliance_of(MALLORY_ID) is None


async def test_alliance_of_reports_esi_being_down(eve: EveClient, fake: FakeEve):
    fake.esi_down = True
    with pytest.raises(EveUnavailable):
        await eve.alliance_of(ALICE_ID)
    fake.esi_down = False
    for status in (500, 503, 420, 429):
        fake.esi_status = status
        with pytest.raises(EveUnavailable):
            await eve.alliance_of(ALICE_ID)


async def test_character_esi_does_not_know_has_no_alliance(eve: EveClient, fake: FakeEve):
    fake.esi_status = 404
    assert await eve.alliance_of(ALICE_ID) is None


@pytest.mark.parametrize("status", [301, 400, 401, 403])
async def test_any_other_esi_answer_is_an_outage(eve: EveClient, fake: FakeEve, status: int):
    fake.esi_status = status
    with pytest.raises(EveUnavailable):
        await eve.alliance_of(ALICE_ID)
