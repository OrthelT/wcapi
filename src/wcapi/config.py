import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Self
from urllib.parse import urlsplit

from dotenv import dotenv_values
from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from wcapi.markets import Market

SHA256_HEX = re.compile(r"[0-9a-f]{64}")

# Where hosted AI clients receive the sign-in result. Terminal clients use localhost, which is
# always allowed; any other address must be listed. Claude documents both hosts; ChatGPT uses
# this fixed address for servers that identify their issuer, and a per-server address otherwise.
# Antigravity uses the first of its two addresses locally and the second for Remote Agents.
DEFAULT_SSO_REDIRECT_ALLOWLIST = [
    "https://claude.ai/api/mcp/auth_callback",
    "https://claude.com/api/mcp/auth_callback",
    "https://chatgpt.com/connector_platform_oauth_redirect",
    "https://antigravity.google/oauth-callback",
    "https://antigravity.google.com/oauth/callback",
]
_SSO_REQUIRED = ("eve_client_id", "eve_client_secret", "public_url", "sso_signing_key")
MIN_SIGNING_KEY_LENGTH = 32


class ApiUser(BaseModel):
    """Who a bearer token belongs to and which feature-gated routes it may call."""

    username: str
    features: frozenset[str] = frozenset()


class Settings(BaseSettings):
    # hide_input_in_errors: a validation error must not print a token into the service log.
    model_config = SettingsConfigDict(
        env_prefix="WCAPI_", env_file=".env", extra="ignore", hide_input_in_errors=True
    )

    # The markets served (wcapi/markets.py). A relative path is resolved from the working
    # directory, which in production is the repository checkout.
    markets_file: str = "settings.toml"

    # Local replica of the primary market (wcmktnewkeep.db): the sync process writes it, the API
    # reads it. The replicas of the other markets are kept in the same directory.
    replica_path: str = "wcmktnewkeep.db"
    # Database the API reads for the primary market. Empty means the replica at replica_path.
    database_url: str = ""

    # Turso Cloud source for the primary market's replica. The sync process refuses to start
    # without both. `market_turso_source` reads the other markets' sources.
    turso_url: str | None = None
    turso_auth_token: SecretStr | None = None
    # Turso Cloud source for the SDE database's replica, which tells whether an item can be built.
    # Optional: without both it is not synced, and `is_buildable` is null.
    sde_turso_url: str | None = None
    sde_turso_auth_token: SecretStr | None = None
    # Minutes to wait after a pull *finishes* before the next pull.
    sync_interval_minutes: float = 5

    # Origins allowed to call the API from a browser. "*" suits public read data with bearer
    # tokens (no cookies). List explicit origins before adding cookie-based auth.
    cors_allow_origins: list[str] = ["*"]

    # Bearer tokens the API accepts: SHA-256 hex digest of each token -> its user. The tokens
    # themselves are never stored, so a leaked settings file exposes none. Empty means every
    # request gets 401. docs/deployment.md "API tokens" shows how to issue one.
    api_tokens: dict[str, ApiUser] = {}

    # EVE SSO sign-in (docs/developers.md "How EVE SSO Sign-In Works"). It is on when the next
    # four are all set; setting only some of them is an error. With none set, only api_tokens
    # grant access.
    # Credentials of the EVE application registered at developers.eveonline.com.
    eve_client_id: str | None = None
    eve_client_secret: SecretStr | None = None
    # Address users reach this API at, e.g. https://api.wintercomarkets.space. The EVE
    # application's callback must be this plus "/callback".
    public_url: str | None = None
    # Signs everything sign-in hands out (wcapi/sso/signing.py). Changing it signs everyone out.
    sso_signing_key: SecretStr | None = None
    # Alliances whose characters may sign in. A relative path is resolved from the working
    # directory, which in production is the repository checkout.
    authorized_alliances_file: str = "authorized-users.json"
    # Non-localhost addresses a client may ask the sign-in result to be sent to.
    sso_redirect_allowlist: list[str] = DEFAULT_SSO_REDIRECT_ALLOWLIST
    # ESI has daily downtime. A refresh during an ESI outage reuses the alliance ESI last
    # confirmed, if that confirmation is no older than this many hours. 0 refuses every
    # refresh while ESI is down.
    esi_grace_hours: float = Field(default=24, ge=0)

    @field_validator(*_SSO_REQUIRED, mode="before")
    @classmethod
    def _blank_is_unset(cls, value: Any) -> Any:
        """A settings file may list the keys with nothing after "=": treat that as not set."""
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("public_url")
    @classmethod
    def _public_url_without_trailing_slash(cls, url: str | None) -> str | None:
        return None if url is None else url.strip().rstrip("/")

    def market_replica_path(self, market: Market) -> Path:
        """Where the replica of a market other than the primary one is kept."""
        return Path(self.replica_path).with_name(market.database_file)

    @property
    def sde_replica_path(self) -> Path:
        """Where the replica of the SDE database is kept: next to the market replicas."""
        return Path(self.replica_path).with_name("sdelite2.db")

    def market_turso_source(self, market: Market) -> tuple[str, SecretStr]:
        """Turso Cloud URL and auth token of a market other than the primary one; "" if not set.
        The variable names depend on settings.toml, so they cannot be fields of this class."""
        env_file = self.model_config.get("env_file")
        values = dotenv_values(env_file) if isinstance(env_file, str) else {}
        values = {**values, **os.environ}
        url = (values.get(market.turso_url_env) or "").strip()
        token = (values.get(market.turso_token_env) or "").strip()
        return url, SecretStr(token)

    def check_sso(self) -> None:
        """Raise ValueError if the EVE SSO settings cannot work. The API calls this at startup.
        It is not a validator, because wcapi-sync reads the same settings file and must keep
        updating the replica when only the sign-in settings are wrong."""
        missing = [name for name in _SSO_REQUIRED if getattr(self, name) is None]
        if not missing:
            assert self.public_url is not None and self.sso_signing_key is not None
            parts = urlsplit(self.public_url)
            local = parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1")
            if not (parts.scheme == "https" or local) or not parts.hostname:
                raise ValueError("WCAPI_PUBLIC_URL must start with https:// (or http://localhost)")
            if parts.path or parts.query or parts.fragment or parts.username:
                raise ValueError(
                    "WCAPI_PUBLIC_URL must be an address without a path, e.g. https://host"
                )
            if len(self.sso_signing_key.get_secret_value()) < MIN_SIGNING_KEY_LENGTH:
                raise ValueError(
                    f"WCAPI_SSO_SIGNING_KEY needs at least {MIN_SIGNING_KEY_LENGTH} characters"
                )
        elif len(missing) < len(_SSO_REQUIRED):
            names = ", ".join(f"WCAPI_{name.upper()}" for name in missing)
            raise ValueError(f"EVE SSO sign-in is partly configured: {names} not set")

    @property
    def sso_enabled(self) -> bool:
        return all(getattr(self, name) is not None for name in _SSO_REQUIRED)

    @field_validator("api_tokens")
    @classmethod
    def _keys_are_sha256_digests(cls, tokens: dict[str, ApiUser]) -> dict[str, ApiUser]:
        for key in tokens:
            if not SHA256_HEX.fullmatch(key):
                raise ValueError(
                    "each api_tokens key must be the SHA-256 hex digest of a token "
                    "(64 lowercase hex characters), not the token itself"
                )
        return tokens

    @model_validator(mode="after")
    def _default_database_url(self) -> Self:
        if not self.database_url:
            # An absolute replica_path gives the four slashes SQLAlchemy needs.
            self.database_url = f"sqlite+aioturso:///{self.replica_path}"
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
