import re
from functools import lru_cache
from typing import Self

from pydantic import BaseModel, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

SHA256_HEX = re.compile(r"[0-9a-f]{64}")


class ApiUser(BaseModel):
    """Who a bearer token belongs to and which feature-gated routes it may call."""

    username: str
    features: frozenset[str] = frozenset()


class Settings(BaseSettings):
    # hide_input_in_errors: a validation error must not print a token into the service log.
    model_config = SettingsConfigDict(
        env_prefix="WCAPI_", env_file=".env", extra="ignore", hide_input_in_errors=True
    )

    # Local replica of wcmktnewkeep.db: the sync process writes it, the API reads it.
    replica_path: str = "wcmktnewkeep.db"
    # Database the API reads. Empty means the replica at replica_path.
    database_url: str = ""

    # Turso Cloud source for the replica. The sync process refuses to start without both.
    turso_url: str | None = None
    turso_auth_token: SecretStr | None = None
    # Minutes to wait after a pull *finishes* before the next pull.
    sync_interval_minutes: float = 5

    # Origins allowed to call the API from a browser. "*" suits public read data with bearer
    # tokens (no cookies). List explicit origins before adding cookie-based auth.
    cors_allow_origins: list[str] = ["*"]

    # Bearer tokens the API accepts: SHA-256 hex digest of each token -> its user. The tokens
    # themselves are never stored, so a leaked settings file exposes none. Empty means every
    # request gets 401. README.md "API tokens" shows how to issue one.
    api_tokens: dict[str, ApiUser] = {}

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
