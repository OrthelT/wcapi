"""Everything wcapi asks of EVE: exchange a sign-in code, validate the EVE access token and
look up a character's alliance.

The EVE access token is used once, to learn which character signed in, and then dropped. The
alliance lookup is a public ESI endpoint and needs no token.
"""

import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt

SSO = "https://login.eveonline.com"
AUTHORIZE_URL = f"{SSO}/v2/oauth/authorize"
TOKEN_URL = f"{SSO}/v2/oauth/token"
JWKS_URL = f"{SSO}/oauth/jwks"
AFFILIATION_URL = "https://esi.evetech.net/characters/affiliation"

# EVE has issued tokens with both forms.
ACCEPTED_ISSUERS = ("login.eveonline.com", "https://login.eveonline.com")
AUDIENCE = "EVE Online"
# Signing in only has to prove who the character is; publicData grants nothing else.
SCOPE = "publicData"
# Asymmetric only: accepting HS256 would let anyone sign a token with EVE's public key.
SIGNING_ALGORITHMS = frozenset({"RS256", "ES256"})
JWKS_TTL_SECONDS = 300
ESI_COMPATIBILITY_DATE = "2026-11-19"
TIMEOUT_SECONDS = 10


@dataclass(frozen=True)
class Character:
    character_id: int
    name: str


class EveError(Exception):
    """Sign-in can't continue. The message is safe to show to the person signing in."""


class EveUnavailable(EveError):
    """EVE SSO or ESI did not answer, so nothing is known either way. Trying again may work."""


class EveClient:
    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        callback_url: str,
        user_agent: str = "wcapi",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._callback_url = callback_url
        self._user_agent = user_agent
        self._transport = transport  # tests pass a fake EVE here
        self._client: httpx.AsyncClient | None = None
        self._jwks: dict[str, dict[str, Any]] = {}
        self._jwks_expires = 0.0

    @property
    def _http(self) -> httpx.AsyncClient:
        # Created on first use, inside the running event loop, and again after `aclose`.
        if self._client is None:
            self._client = httpx.AsyncClient(
                transport=self._transport,
                headers={"User-Agent": self._user_agent},
                timeout=TIMEOUT_SECONDS,
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def authorize_url(self, state: str) -> str:
        """Where to send the browser so the user can pick a character and approve."""
        query = urlencode(
            {
                "response_type": "code",
                "redirect_uri": self._callback_url,
                "client_id": self._client_id,
                "scope": SCOPE,
                "state": state,
            }
        )
        return f"{AUTHORIZE_URL}?{query}"

    async def exchange_code(self, code: str) -> Character:
        """Trade the code EVE sent to the callback for the character who signed in."""
        try:
            response = await self._http.post(
                TOKEN_URL,
                data={"grant_type": "authorization_code", "code": code},
                auth=(self._client_id, self._client_secret),
            )
        except httpx.HTTPError:
            raise EveUnavailable("EVE's sign-in service did not answer.") from None
        if response.status_code >= 500:
            raise EveUnavailable("EVE's sign-in service is having problems.")
        if response.status_code != 200:
            raise EveError("EVE did not accept the sign-in. It may have expired.")
        try:
            token = response.json()["access_token"]
        except (ValueError, KeyError, TypeError):
            raise EveError("EVE's sign-in service sent an unreadable answer.") from None
        if not isinstance(token, str):
            raise EveError("EVE's sign-in service sent an unreadable answer.")
        return await self.validate_access_token(token)

    async def _signing_key(self, kid: str) -> dict[str, Any] | None:
        fetched = False
        if time.monotonic() >= self._jwks_expires:
            await self._fetch_jwks()
            fetched = True
        key = self._jwks.get(kid)
        if key is None and not fetched:
            # EVE may have rotated its keys since the last fetch.
            await self._fetch_jwks()
            key = self._jwks.get(kid)
        return key

    async def _fetch_jwks(self) -> None:
        try:
            response = await self._http.get(JWKS_URL)
            response.raise_for_status()
            keys = response.json()["keys"]
            self._jwks = {key["kid"]: key for key in keys}
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise EveUnavailable(
                "EVE's sign-in service did not provide its signing keys."
            ) from None
        self._jwks_expires = time.monotonic() + JWKS_TTL_SECONDS

    async def validate_access_token(self, token: str) -> Character:
        """Check that EVE issued `token` to this application, and return its character."""
        invalid = EveError("EVE's sign-in token could not be verified.")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.InvalidTokenError:
            raise invalid from None
        key = await self._signing_key(str(header.get("kid")))
        if key is None or key.get("alg") not in SIGNING_ALGORITHMS:
            raise invalid
        try:
            claims = jwt.decode(
                token,
                key=jwt.PyJWK(key).key,
                algorithms=[key["alg"]],
                audience=AUDIENCE,
                issuer=ACCEPTED_ISSUERS,
                options={"require": ["exp", "sub", "aud", "iss"]},
                leeway=10,
            )
        except (jwt.InvalidTokenError, jwt.PyJWKError):
            raise invalid from None

        # `aud` holds both "EVE Online" and the application the token was issued to. Without
        # this check a token from any other EVE application would sign its character in here.
        audience = claims["aud"]
        if self._client_id not in ([audience] if isinstance(audience, str) else audience):
            raise invalid
        # sub has the form "CHARACTER:EVE:<character id>"
        kind, _, character_id = str(claims["sub"]).rpartition(":")
        if kind != "CHARACTER:EVE" or not (character_id.isascii() and character_id.isdigit()):
            raise invalid
        return Character(int(character_id), str(claims.get("name") or character_id))

    async def alliance_of(self, character_id: int) -> int | None:
        """The character's current alliance, or None when its corporation is in none."""
        unavailable = EveUnavailable("EVE's API could not confirm the character's alliance.")
        try:
            response = await self._http.post(
                AFFILIATION_URL,
                json=[character_id],
                headers={
                    "Accept": "application/json",
                    "X-Compatibility-Date": ESI_COMPATIBILITY_DATE,
                },
            )
        except httpx.HTTPError:
            raise unavailable from None
        if response.status_code == 404:
            # ESI does not know the character (deleted since it signed in).
            return None
        if response.status_code != 200:
            # Rate limits, server errors, and refusals of this server (its address, user agent
            # or compatibility date) say nothing about the character. Reading them as "no
            # alliance" would sign everyone out.
            raise unavailable
        try:
            for entry in response.json():
                if entry["character_id"] == character_id:
                    alliance_id = entry.get("alliance_id")
                    return alliance_id if isinstance(alliance_id, int) else None
        except (ValueError, KeyError, TypeError):
            raise unavailable from None
        return None
