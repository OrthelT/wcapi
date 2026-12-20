"""Sign and verify the values wcapi hands to clients during EVE SSO sign-in.

Nothing is stored: the API runs several workers, and any of them can verify a value another
one signed. Each purpose ("access", "refresh", "code", ...) gets its own key derived from the
configured key, so a value signed for one purpose never verifies for another.
"""

import hashlib
import hmac
import time
from typing import Any

import jwt

ALGORITHM = "HS256"


class Signer:
    def __init__(self, key: str) -> None:
        self._key = key.encode()

    def _key_for(self, use: str) -> bytes:
        return hmac.new(self._key, f"wcapi-sso:{use}".encode(), hashlib.sha256).digest()

    def sign(
        self, use: str, payload: dict[str, Any], *, ttl: int | None, now: float | None = None
    ) -> str:
        """Return a signed value for `use`. `ttl` is its lifetime in seconds; None never expires."""
        claims = dict(payload)
        if ttl is not None:
            claims["exp"] = int(time.time() if now is None else now) + ttl
        return jwt.encode(claims, self._key_for(use), algorithm=ALGORITHM)

    def verify(self, use: str, token: str, *, now: float | None = None) -> dict[str, Any] | None:
        """Return the payload, or None when `token` is forged, expired or signed for another use."""
        try:
            # Expiry is checked below against `now` so tests can control the clock.
            claims = jwt.decode(
                token,
                self._key_for(use),
                algorithms=[ALGORITHM],
                options={"verify_exp": False, "verify_aud": False, "verify_iat": False},
            )
        except jwt.InvalidTokenError:
            return None
        exp = claims.get("exp")
        if exp is not None:
            if not isinstance(exp, int) or exp <= (time.time() if now is None else now):
                return None
        return claims

    def derive(self, use: str, value: str) -> str:
        """A stable secret for `value`, e.g. a client secret recomputed from its client ID."""
        return hmac.new(self._key_for(use), value.encode(), hashlib.sha256).hexdigest()
