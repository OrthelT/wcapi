"""The few settings the admin tool shows: read them, validate input, write only what changed."""

import json
import math
import re
from collections.abc import Collection, Sequence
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


def _read_interval(raw: str | None) -> float:
    try:
        value = float(raw) if raw else DEFAULT_INTERVAL_MINUTES
    except ValueError:
        raise SettingsError(f"{INTERVAL_KEY} is not a number.") from None
    if not math.isfinite(value):  # float() accepts "nan", "inf" and "1e400"
        raise SettingsError(f"{INTERVAL_KEY} is not a number.")
    return value


def load(api_env: Path, sync_env: Path) -> SettingsView:
    api = envfile.read_lines(api_env)
    sync = envfile.read_lines(sync_env)
    interval = _read_interval(envfile.get_value(sync, INTERVAL_KEY))
    any_origin, origins = _read_origins(envfile.get_value(api, ORIGINS_KEY))
    return SettingsView(
        interval_minutes=interval,
        turso_url=envfile.get_value(sync, URL_KEY) or "",
        credential_set=bool(envfile.get_value(sync, CREDENTIAL_KEY)),
        any_origin=any_origin,
        origins=origins,
    )


def load_forgiving(api_env: Path, sync_env: Path) -> tuple[SettingsView, tuple[str, ...]]:
    """Like `load`, but an unreadable value gets its default (every 5 minutes, any website)
    and its key is returned, so the owner can repair it on the Settings screen."""
    api = envfile.read_lines(api_env)
    sync = envfile.read_lines(sync_env)
    bad: list[str] = []
    try:
        interval = _read_interval(envfile.get_value(sync, INTERVAL_KEY))
    except SettingsError:
        interval = float(DEFAULT_INTERVAL_MINUTES)
        bad.append(INTERVAL_KEY)
    try:
        any_origin, origins = _read_origins(envfile.get_value(api, ORIGINS_KEY))
    except SettingsError:
        any_origin, origins = True, ()
        bad.append(ORIGINS_KEY)
    view = SettingsView(
        interval_minutes=interval,
        turso_url=envfile.get_value(sync, URL_KEY) or "",
        credential_set=bool(envfile.get_value(sync, CREDENTIAL_KEY)),
        any_origin=any_origin,
        origins=origins,
    )
    return view, tuple(bad)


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
    force: Collection[str] = (),
) -> list[Edit]:
    """Only what differs from `view` (plus the keys in `force`), in the order interval,
    credential, origins."""
    result: list[Edit] = []
    if interval != view.interval_minutes or INTERVAL_KEY in force:
        result.append(Edit(sync_env, INTERVAL_KEY, str(interval), SYNC_UNIT))
    if credential is not None:
        result.append(Edit(sync_env, CREDENTIAL_KEY, credential, SYNC_UNIT))
    if (
        any_origin != view.any_origin
        or (not any_origin and origins != view.origins)
        or ORIGINS_KEY in force
    ):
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
