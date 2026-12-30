"""The markets wcapi serves, read from `settings.toml`.

Each `[markets.<key>]` table is one market, and mkts_backend writes one Turso Cloud database per
market. The key (`primary`, `deployment`) is what callers pass as `market`; it matches
mkts_backend's `--market` option.
"""

import tomllib
from pathlib import Path

from pydantic import BaseModel, ValidationError

PRIMARY = "primary"


class MarketsFileError(Exception):
    """settings.toml cannot be used. One sentence."""


class Market(BaseModel):
    name: str
    short_name: str
    region_id: int
    system_id: int
    structure_id: int
    # Names the Turso Cloud settings of every market but the primary one: see `turso_url_env`.
    database_alias: str
    # File name of the local replica. WCAPI_REPLICA_PATH decides the primary market's.
    database_file: str

    @property
    def turso_url_env(self) -> str:
        return f"TURSO_{self.database_alias.upper()}_URL"

    @property
    def turso_token_env(self) -> str:
        return f"TURSO_{self.database_alias.upper()}_TOKEN"


def load_markets(path: str | Path) -> dict[str, Market]:
    """Every market by key, the primary market first."""
    try:
        tables = tomllib.loads(Path(path).read_text(encoding="utf-8")).get("markets", {})
        markets = {key: Market.model_validate(table) for key, table in tables.items()}
    except (OSError, tomllib.TOMLDecodeError, ValidationError) as exc:
        raise MarketsFileError(f"cannot read markets from {path}: {exc}") from exc
    if PRIMARY not in markets:
        raise MarketsFileError(f"{path} has no [markets.{PRIMARY}] table")
    return {PRIMARY: markets.pop(PRIMARY), **markets}
