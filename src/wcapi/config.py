from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="WCAPI_", env_file=".env", extra="ignore")

    database_url: str = "sqlite+aioturso:///wcapi.db"

    # Turso Cloud source for the local replica. The sync process refuses to start without both.
    turso_url: str | None = None
    turso_auth_token: SecretStr | None = None
    # Local replica file the sync process writes and the API reads (via database_url).
    replica_path: str = "wcmktnewkeep.db"
    # Minutes to wait after a pull *finishes* before the next pull.
    sync_interval_minutes: float = 5

    esi_base_url: str = "https://esi.evetech.net"
    # Pinned in one place; bump deliberately after reviewing ESI changelog.
    esi_compatibility_date: str = "2026-08-18"
    # ESI asks for a contact in the User-Agent. Set WCAPI_ESI_CONTACT (an email address or EVE
    # character name); the worker refuses to start without it.
    esi_contact: str | None = None

    # Origins allowed to call the API from a browser. "*" suits public read data with bearer
    # tokens (no cookies). List explicit origins before adding cookie-based auth.
    cors_allow_origins: list[str] = ["*"]

    # Toy scope: which market data to ingest.
    market_region_ids: list[int] = [10000002]  # The Forge
    market_type_ids: list[int] = [34]  # Tritanium (ESI history requires a type_id)

    # Stagger: minutes to wait after a job *finishes* before it runs again.
    regions_interval_minutes: float = 60
    history_interval_minutes: float = 60

    # Slow down when the rate-limit bucket / legacy error budget gets this low.
    ratelimit_low_watermark: int = 5
    error_limit_low_watermark: int = 20
    # Circuit breaker: trip after this many 4xx responses within the window.
    breaker_max_errors: int = 5
    breaker_window_seconds: float = 60
    breaker_cooldown_seconds: float = 300

    @property
    def esi_user_agent(self) -> str:
        contact = f"{self.esi_contact}; " if self.esi_contact else ""
        return f"wcapi/0.1.0 ({contact}+https://github.com/OrthelT/wcapi)"


@lru_cache
def get_settings() -> Settings:
    return Settings()
