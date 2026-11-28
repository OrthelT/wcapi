from functools import lru_cache
from typing import Self

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="WCAPI_", env_file=".env", extra="ignore")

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

    @model_validator(mode="after")
    def _default_database_url(self) -> Self:
        if not self.database_url:
            # An absolute replica_path gives the four slashes SQLAlchemy needs.
            self.database_url = f"sqlite+aioturso:///{self.replica_path}"
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
