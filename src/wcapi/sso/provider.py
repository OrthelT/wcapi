"""wcapi as an OAuth authorization server that signs users in through EVE.

The MCP SDK's handlers (`/authorize`, `/token`, `/register`) call this provider. Nothing is
stored: the client ID, the state sent through EVE, the authorization code and both tokens are
signed values (`signing.py`) that carry what the next step needs.

    /authorize -> EVE -> /callback (`complete_sign_in`) -> client -> /token
"""

import hashlib
import hmac
import logging
import secrets
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode, urlsplit

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl, ValidationError

from wcapi.config import ApiUser
from wcapi.sso.eve import Character, EveClient, EveError, EveUnavailable
from wcapi.sso.signing import Signer

log = logging.getLogger("wcapi.sso")

ACCESS_TTL = 60 * 60
# Each refresh issues a new refresh token, so a client in use stays signed in.
REFRESH_TTL = 30 * 24 * 60 * 60
CODE_TTL = 2 * 60
# Time to pick a character and approve on EVE's page.
STATE_TTL = 10 * 60

LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
CLIENT_AUTH_METHODS = frozenset({"none", "client_secret_post", "client_secret_basic"})
# wcapi's own docs page (`api/docs.html`). It is built in instead of registered, so its client
# ID can be written into the page and is the same on every worker.
DOCS_CLIENT_ID = "wcapi-docs"


class SsoCode(AuthorizationCode):
    character_name: str
    alliance_id: int


class SsoRefreshToken(RefreshToken):
    character_name: str
    alliance_id: int
    # When ESI last confirmed alliance_id.
    checked_at: int


class SignInRefused(Exception):
    """EVE confirmed the character, but it is not in an authorized alliance."""

    def __init__(self, character: Character, retry_url: str) -> None:
        super().__init__(character.name)
        self.character = character
        self.retry_url = retry_url


class SignInFailed(Exception):
    """Sign-in could not be completed. `message` is safe to show in the browser."""

    def __init__(self, message: str, *, status: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


def _normalize(uri: str) -> str | None:
    try:
        return str(AnyUrl(uri))
    except ValidationError:
        return None


def _is_loopback(uri: str) -> bool:
    """Plain http on this machine: where a program the user runs listens for the sign-in."""
    parts = urlsplit(uri)
    return parts.scheme == "http" and parts.hostname in LOOPBACK_HOSTS and not parts.username


def _client_ref(client_id: str | None) -> str:
    """Short stand-in for a client ID inside other signed values (client IDs are long)."""
    return hashlib.sha256((client_id or "").encode()).hexdigest()[:32]


class SsoProvider:
    def __init__(
        self,
        *,
        signer: Signer,
        eve: EveClient,
        alliances: dict[int, str],
        redirect_allowlist: list[str],
        features: frozenset[str],
        consent_url: str,
        docs_redirect_url: str,
        esi_grace: float,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._signer = signer
        self._eve = eve
        self._alliances = alliances
        self._consent_url = consent_url
        # As AnyUrl writes it, because it is compared with redirect addresses from requests.
        self._docs_redirect_url = str(AnyUrl(docs_redirect_url))
        self._allowlist = frozenset(filter(None, map(_normalize, redirect_allowlist)))
        self._features = features
        # Seconds an ESI alliance confirmation stays usable while ESI is down
        # (Settings.esi_grace_hours).
        self._esi_grace = esi_grace
        self._clock = clock

    # --- helpers ---------------------------------------------------------------------------

    def _sign(self, use: str, payload: dict[str, Any], ttl: int | None) -> str:
        return self._signer.sign(use, payload, ttl=ttl, now=self._clock())

    def _verify(self, use: str, token: str) -> dict[str, Any] | None:
        return self._signer.verify(use, token, now=self._clock())

    def redirect_allowed(self, uri: str) -> bool:
        """Anyone may register a client, so the redirect address decides who can receive a
        sign-in. Allowed: plain-http loopback (an app on the user's own machine, any port) and
        the configured list (hosted clients)."""
        normalized = _normalize(uri)
        if normalized is None or urlsplit(normalized).fragment:
            return False
        return _is_loopback(normalized) or normalized in self._allowlist

    def _needs_consent(self, uri: str) -> bool:
        """Whether a sign-in sent to `uri` goes through `/consent`: only when another site
        receives it. The docs page's address is on wcapi itself, and the authorization code
        stays in the browser that signed in: no other site can read it there."""
        return not _is_loopback(uri) and uri != self._docs_redirect_url

    def user_for_token(self, token: str) -> ApiUser | None:
        """The user an access token stands for, or None. Local check: no call to EVE."""
        claims = self._verify("access", token)
        if claims is None:
            return None
        # The list is read at startup, so removing an alliance takes effect on restart
        # without waiting for tokens to expire.
        if claims.get("al") not in self._alliances:
            return None
        return ApiUser(username=str(claims.get("name")), features=self._features)

    # --- client registration ---------------------------------------------------------------

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        uris = [str(uri) for uri in client_info.redirect_uris or []]
        refused = [uri for uri in uris if not self.redirect_allowed(uri)]
        if refused or not uris:
            raise RegistrationError(
                "invalid_redirect_uri",
                "redirect_uris must be http://localhost or http://127.0.0.1 addresses, or "
                f"addresses this server lists. Not allowed: {', '.join(refused)}",
            )
        method = client_info.token_endpoint_auth_method
        if method not in CLIENT_AUTH_METHODS:
            raise RegistrationError(
                "invalid_client_metadata", f"token_endpoint_auth_method {method} is not supported"
            )
        # The registration is the client ID: any worker can read it back in `get_client`.
        client_id = self._sign(
            "client",
            {
                # Random, so two registrations with the same details get different IDs and
                # secrets: otherwise anyone could re-register a client and learn its secret.
                "jti": secrets.token_urlsafe(12),
                "r": uris,
                "m": method,
                "n": (client_info.client_name or "")[:80],
                "s": client_info.scope,
            },
            ttl=None,
        )
        client_info.client_id = client_id
        client_info.client_secret = self._client_secret(client_id, method)
        client_info.client_secret_expires_at = None

    def _client_secret(self, client_id: str, method: str | None) -> str | None:
        return None if method == "none" else self._signer.derive("client-secret", client_id)

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        if client_id == DOCS_CLIENT_ID:
            return OAuthClientInformationFull(
                client_id=DOCS_CLIENT_ID,
                redirect_uris=[AnyUrl(self._docs_redirect_url)],
                token_endpoint_auth_method="none",
                client_name="wcapi docs",
            )
        claims = self._verify("client", client_id)
        if claims is None:
            return None
        uris = claims.get("r")
        method = claims.get("m")
        # The allowlist may have shrunk since the client registered.
        if not isinstance(uris, list) or not uris or not all(map(self.redirect_allowed, uris)):
            return None
        return OAuthClientInformationFull(
            client_id=client_id,
            client_secret=self._client_secret(client_id, method),
            redirect_uris=[AnyUrl(uri) for uri in uris],
            token_endpoint_auth_method=method,
            client_name=claims.get("n") or None,
            scope=claims.get("s"),
        )

    # --- /authorize and /callback ------------------------------------------------------------

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        """Send the browser to EVE. What the client asked for travels in the signed state and
        comes back to `/callback`.

        A hosted client goes through `/consent` first. Anyone can register a client and send
        someone a link to `/authorize`, and EVE's page names only wcapi, so the user must be
        told which site receives the sign-in. A client on the user's own machine and wcapi's
        own docs page skip this."""
        state = self._sign(
            "state",
            {
                # Names this sign-in. `/consent` puts a value derived from it in a cookie and
                # `/callback` requires that cookie, so approval can't be skipped or borrowed.
                "n": secrets.token_urlsafe(12),
                "cid": _client_ref(client.client_id),
                "cn": client.client_name or "",
                "ru": str(params.redirect_uri),
                "rx": params.redirect_uri_provided_explicitly,
                "cc": params.code_challenge,
                "st": params.state,
                "sc": params.scopes or [],
                "rs": params.resource,
            },
            ttl=STATE_TTL,
        )
        if self._needs_consent(str(params.redirect_uri)):
            return f"{self._consent_url}?{urlencode({'request': state})}"
        return self._eve.authorize_url(state)

    def consent(self, request: str) -> tuple[str, str] | None:
        """For the `/consent` page: the site that will receive the sign-in and the name the
        client gave itself. None for a request wcapi did not issue or that has expired."""
        claims = self._verify("state", request)
        if claims is None:
            return None
        return urlsplit(claims["ru"]).hostname or claims["ru"], claims["cn"]

    def approve(self, request: str) -> tuple[str, str] | None:
        """The user approved on the `/consent` page. Returns the address at EVE to continue to
        and the value for the approval cookie, or None for an invalid request."""
        claims = self._verify("state", request)
        if claims is None:
            return None
        return self._eve.authorize_url(request), self._approval(claims["n"])

    def _approval(self, nonce: str) -> str:
        return self._signer.derive("consent", nonce)

    async def complete_sign_in(self, eve_code: str, state: str, approval: str | None) -> str:
        """Handle EVE's redirect to `/callback`. `approval` is the browser's approval cookie.
        Returns the client address to send the browser to, with an authorization code.
        Raises SignInRefused or SignInFailed."""
        request = self._verify("state", state)
        if request is None:
            raise SignInFailed(
                "This sign-in link has expired or was not started by wcapi. "
                "Go back to your application and start signing in again."
            )
        # A hosted sign-in completes only in the browser that approved it on `/consent`.
        # Without this, someone could start one for their own account at the hosted site and
        # send the EVE link to an alliance member, who would see only EVE's page.
        if self._needs_consent(request["ru"]) and not hmac.compare_digest(
            (approval or "").encode(), self._approval(request["n"]).encode()
        ):
            raise SignInFailed(
                "This sign-in was not approved in this browser. "
                "Go back to the application you are connecting and start signing in again."
            )
        try:
            character = await self._eve.exchange_code(eve_code)
            alliance_id = await self._eve.alliance_of(character.character_id)
        except EveUnavailable as exc:
            log.warning("sign-in failed: %s", exc)
            raise SignInFailed(f"{exc} Try again in a few minutes.", status=502) from None
        except EveError as exc:
            raise SignInFailed(f"{exc} Go back to your application and start again.") from None

        who = f"{character.name!r} ({character.character_id})"
        if alliance_id not in self._alliances:
            log.info("sign-in refused: %s, alliance %s is not authorized", who, alliance_id)
            retry = {key: value for key, value in request.items() if key != "exp"}
            raise SignInRefused(
                character, self._eve.authorize_url(self._sign("state", retry, STATE_TTL))
            )
        log.info("sign-in: %s of %s", who, self._alliances[alliance_id])

        code = self._sign(
            "code",
            {
                "cid": request["cid"],
                "ru": request["ru"],
                "rx": request["rx"],
                "cc": request["cc"],
                "sc": request["sc"],
                "rs": request["rs"],
                # A string: PyJWT rejects any token whose `sub` is not one.
                "sub": str(character.character_id),
                "name": character.name,
                "al": alliance_id,
            },
            ttl=CODE_TTL,
        )
        return construct_redirect_uri(request["ru"], code=code, state=request["st"])

    # --- /token ----------------------------------------------------------------------------

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> SsoCode | None:
        # Known limit: RFC 6749 says an authorization code is single-use, but nothing is
        # stored, so the same authorization code can be exchanged again until CODE_TTL ends.
        # A second exchange also needs the PKCE verifier, and the authorization code lasts
        # two minutes, so this is accepted rather than adding state that all workers share.
        claims = self._verify("code", authorization_code)
        if claims is None or claims["cid"] != _client_ref(client.client_id):
            return None
        return SsoCode(
            code=authorization_code,
            scopes=claims["sc"],
            expires_at=claims["exp"],
            client_id=client.client_id or "",
            code_challenge=claims["cc"],
            redirect_uri=AnyUrl(claims["ru"]),
            redirect_uri_provided_explicitly=claims["rx"],
            resource=claims["rs"],
            subject=claims["sub"],
            character_name=claims["name"],
            alliance_id=claims["al"],
        )

    def _issue(
        self,
        client: OAuthClientInformationFull,
        *,
        character_id: str,
        name: str,
        alliance_id: int,
        scopes: list[str],
        checked_at: int,
    ) -> OAuthToken:
        access = self._sign(
            "access", {"sub": character_id, "name": name, "al": alliance_id}, ACCESS_TTL
        )
        refresh = self._sign(
            "refresh",
            {
                "sub": character_id,
                "name": name,
                "al": alliance_id,
                "cid": _client_ref(client.client_id),
                "sc": scopes,
                "chk": checked_at,
            },
            REFRESH_TTL,
        )
        return OAuthToken(
            access_token=access,
            expires_in=ACCESS_TTL,
            refresh_token=refresh,
            scope=" ".join(scopes) or None,
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: SsoCode
    ) -> OAuthToken:
        return self._issue(
            client,
            character_id=authorization_code.subject or "",
            name=authorization_code.character_name,
            alliance_id=authorization_code.alliance_id,
            scopes=authorization_code.scopes,
            # `/callback` asked ESI at most CODE_TTL ago.
            checked_at=int(self._clock()),
        )

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> SsoRefreshToken | None:
        claims = self._verify("refresh", refresh_token)
        if claims is None or claims["cid"] != _client_ref(client.client_id):
            return None
        return SsoRefreshToken(
            token=refresh_token,
            client_id=client.client_id or "",
            scopes=claims["sc"],
            expires_at=claims["exp"],
            subject=claims["sub"],
            character_name=claims["name"],
            alliance_id=claims["al"],
            checked_at=claims["chk"],
        )

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: SsoRefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        """Issue new tokens after asking ESI whether the character is still in an authorized
        alliance: this is what ends access for someone who left."""
        character_id = refresh_token.subject or ""
        who = f"{refresh_token.character_name!r} ({character_id})"
        now = int(self._clock())
        try:
            alliance_id = await self._eve.alliance_of(int(character_id))
            checked_at = now
        except EveUnavailable:
            if now - refresh_token.checked_at > self._esi_grace:
                log.warning("refresh refused: %s, ESI has not confirmed the alliance in time", who)
                raise TokenError(
                    "invalid_grant", "EVE's API could not confirm the character's alliance"
                ) from None
            alliance_id, checked_at = refresh_token.alliance_id, refresh_token.checked_at
        if alliance_id not in self._alliances:
            log.info("refresh refused: %s, alliance %s is not authorized", who, alliance_id)
            raise TokenError("invalid_grant", "the character is not in an authorized alliance")
        return self._issue(
            client,
            character_id=character_id,
            name=refresh_token.character_name,
            alliance_id=alliance_id,
            scopes=scopes,
            checked_at=checked_at,
        )

    # --- required by the SDK's provider interface, not used by wcapi's own routes ------------

    async def load_access_token(self, token: str) -> AccessToken | None:
        claims = self._verify("access", token)
        if claims is None or claims.get("al") not in self._alliances:
            return None
        return AccessToken(
            token=token, client_id="", scopes=[], expires_at=claims["exp"], subject=claims["sub"]
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        """Tokens are not stored, so one token can't be revoked. `/revoke` is not served."""
