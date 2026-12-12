"""The few settings the admin tool shows: read them, validate input, write only what changed."""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from wcapi import envfile
from wcapi.admin.backend import API_UNIT, SYNC_UNIT

INTERVAL_KEY = "WCAPI_SYNC_INTERVAL_MINUTES"
URL_KEY = "WCAPI_TURSO_URL"
CREDENTIAL_KEY = "WCAPI_TURSO_AUTH_TOKEN"
ORIGINS_KEY = "WCAPI_CORS_ALLOW_ORIGINS"
DEFAULT_INTERVAL_MINUTES = 5

_ORIGIN = re.compile(r"https://[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?(:\d{1,5})?")


class SettingsError(Exception):
    """One sentence, ready to show on the screen."""


@dataclass(frozen=True)
class SettingsView:
    interval_minutes: float
    turso_url: str
    credential_set: bool
    any_origin: bool
    origins: tuple[str, ...]


def _read_origins(raw: str | None) -> tuple[bool, tuple[str, ...]]:
    if raw is None or not raw.strip():
        return True, ()
    try:
        parsed = json.loads(raw)
    except ValueError:
        parsed = None
    if not isinstance(parsed, list) or not all(isinstance(o, str) for o in parsed):
        raise SettingsError(f"{ORIGINS_KEY} is not a list of websites.")
    if "*" in parsed:
        return True, ()
    return False, tuple(parsed)


def load(api_env: Path, sync_env: Path) -> SettingsView:
    api = envfile.read_lines(api_env)
    sync = envfile.read_lines(sync_env)
    raw_interval = envfile.get_value(sync, INTERVAL_KEY)
    try:
        interval = float(raw_interval) if raw_interval else DEFAULT_INTERVAL_MINUTES
    except ValueError:
        raise SettingsError(f"{INTERVAL_KEY} is not a number.") from None
    any_origin, origins = _read_origins(envfile.get_value(api, ORIGINS_KEY))
    return SettingsView(
        interval_minutes=interval,
        turso_url=envfile.get_value(sync, URL_KEY) or "",
        credential_set=bool(envfile.get_value(sync, CREDENTIAL_KEY)),
        any_origin=any_origin,
        origins=origins,
    )


def parse_interval(text: str) -> int:
    message = "Enter a whole number of minutes from 1 to 1440."
    stripped = text.strip()
    if not (stripped.isascii() and stripped.isdigit()):
        raise SettingsError(message)
    value = int(stripped)
    if not 1 <= value <= 1440:
        raise SettingsError(message)
    return value


def parse_origins(text: str) -> tuple[str, ...]:
    parts = [p for p in re.split(r"[,\s]+", text) if p]
    if not parts or not all(_ORIGIN.fullmatch(p) for p in parts):
        raise SettingsError("Each website must look like https://example.com")
    return tuple(parts)


def parse_credential(text: str) -> str:
    value = text.strip()
    if not value:
        raise SettingsError("The credential can't be blank.")
    if any(c.isspace() or not c.isprintable() for c in value):
        raise SettingsError("The credential can't contain spaces or line breaks.")
    return value


@dataclass(frozen=True)
class Edit:
    path: Path
    key: str
    value: str = field(repr=False)
    unit: str  # the service that must restart


def edits(
    view: SettingsView,
    api_env: Path,
    sync_env: Path,
    *,
    interval: int,
    any_origin: bool,
    origins: tuple[str, ...],
    credential: str | None,
) -> list[Edit]:
    """Only what differs from `view`, in the order interval, credential, origins."""
    result: list[Edit] = []
    if interval != view.interval_minutes:
        result.append(Edit(sync_env, INTERVAL_KEY, str(interval), SYNC_UNIT))
    if credential is not None:
        result.append(Edit(sync_env, CREDENTIAL_KEY, credential, SYNC_UNIT))
    if any_origin != view.any_origin or (not any_origin and origins != view.origins):
        value = ["*"] if any_origin else list(origins)
        result.append(
            Edit(api_env, ORIGINS_KEY, json.dumps(value, separators=(",", ":")), API_UNIT)
        )
    return result


def write(edits: Sequence[Edit]) -> None:
    """Re-read each file, set its keys and write it once, so other changes survive."""
    by_path: dict[Path, list[Edit]] = {}
    for edit in edits:
        by_path.setdefault(edit.path, []).append(edit)
    for path, group in by_path.items():
        lines = envfile.read_lines(path)
        for edit in group:
            lines = envfile.set_value(lines, edit.key, edit.value)
        envfile.write_lines(path, lines)
