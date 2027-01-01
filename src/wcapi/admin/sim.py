"""An in-memory server for `wcapi-admin --demo` and the tests.

Everything runs on a simulated clock that starts at 2026-12-11 12:00:00 UTC. Pending changes
are kept as one sorted list of (time, callback) events; `sleep` moves the clock forward and
applies every event that falls due. With `realtime=True` the clock follows the wall clock
instead, for the demo. Only the two settings files are real files, under `root`.
"""

import asyncio
import hashlib
import heapq
import itertools
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from wcapi import envfile, tokens
from wcapi.admin.backend import (
    API_UNIT,
    APPLY_UNIT,
    FETCH_UNIT,
    ROLLBACK_UNIT,
    SYNC_UNIT,
    UPDATE_UNIT,
    Commit,
    GitState,
    LogLine,
    NotPermitted,
    Preflight,
    ServerError,
    UnitState,
    is_error,
)

if TYPE_CHECKING:
    from wcapi.admin.backend import Server


@dataclass
class Scenario:
    pending: int = 2  # commits waiting on GitHub (0, 1 or 2)
    service_file_change: bool = True  # the pending commits modify deploy/esi-api.service
    fail_step: Literal[None, "download", "packages", "apply"] = None
    api_down_after_update: bool = False  # the API never answers while the new version is deployed
    api_down_after_env_change: bool = False  # ... while api_env differs from its backup
    sync_down_after_env_change: bool = False  # every pull fails while sync_env differs from its
    # backup (a wrong credential): the data sync stays active and logs the failure
    not_permitted: bool = False  # start() and restart() raise NotPermitted
    fetch_fails: bool = False  # wcapi-fetch cannot reach GitHub
    stale_session: bool = False
    missing: Literal[None, "settings", "journal", "git"] = None
    sync_stale: bool = False  # last "pull ok" was 23 minutes ago
    interrupted: bool = False  # wcapi-update succeeded 10 minutes ago; wcapi-apply never
    # ran; refs/wcapi/previous is set


SCENARIOS: dict[str, Scenario] = {
    "ok": Scenario(),
    "update-fails": Scenario(fail_step="packages"),
    "health-fails": Scenario(api_down_after_update=True),
    "setup-incomplete": Scenario(missing="settings", not_permitted=True),
    "reconnect": Scenario(stale_session=True, not_permitted=True),
    "interrupted": Scenario(interrupted=True),
    "sync-stale": Scenario(sync_stale=True),
}

START = datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)
SERVICES_UP_FOR = timedelta(hours=3, minutes=12)
PULL_INTERVAL = 300.0
PULL_OK = "INFO wcapi.sync: pull ok market=primary changed=False in 0.4s"
PULL_FAILED = "ERROR wcapi.sync: pull failed; reconnecting next iteration"
STARTUP_FAILED = "ERROR:    Application startup failed. Exiting."

HEAD_SUBJECT = (
    "fix: canonical fit doctrine names, OpenAPI price docs, empty sync token, and pragma order"
)
PENDING_SUBJECTS = ("feat: MCP server at /mcp", "fix: strip whitespace from sync token")

DESCRIPTIONS = {
    API_UNIT: "wcapi read API (uvicorn)",
    SYNC_UNIT: "wcapi replica sync (Turso Cloud -> local replicas)",
    FETCH_UNIT: "Check GitHub for a new wcapi version",
    UPDATE_UNIT: "Install the latest wcapi version",
    ROLLBACK_UNIT: "Put back the previous wcapi version",
    APPLY_UNIT: "Install wcapi service files and restart the services",
}

# Same keys as deploy/esi-api.env.example and deploy/wcapi-sync.env.example. Kept here because
# an installed package has no deploy/ directory.
API_ENV_TEXT = """\
# /etc/wcapi/esi-api.env (simulated). Read by esi-api and wcapi-sync.
# systemd keeps everything after "=" literally; don't wrap values in quotes.

# Local replica of wcmktnewkeep.db. wcapi-sync writes it; the API reads it. The replicas of the
# other markets in settings.toml are kept in the same directory.
WCAPI_REPLICA_PATH=/opt/esi-api/data/wcmktnewkeep.db

# Bearer tokens: SHA-256 hex digest of each token -> its user. Don't edit by hand; run
# wcapi-token (see docs/deployment.md "API tokens"). {} means every request gets 401.
WCAPI_API_TOKENS={}

# JSON list. "*" is fine while auth is bearer tokens only.
WCAPI_CORS_ALLOW_ORIGINS=["*"]
"""

SYNC_ENV_TEXT = """\
# /etc/wcapi/wcapi-sync.env (simulated). Read by wcapi-sync only.
# systemd keeps everything after "=" literally; don't wrap values in quotes.

# Turso Cloud database URL, e.g. libsql://<database>-<org>.turso.io
WCAPI_TURSO_URL=
# A read-only Turso token is enough: the sync process only pulls.
WCAPI_TURSO_AUTH_TOKEN=

# The same for the deployment market. Without both, only the primary market is served.
TURSO_WCMKTNORTH_URL=
TURSO_WCMKTNORTH_TOKEN=

# The SDE database (sdelite2), which tells whether an item can be built. Without both,
# `is_buildable` in price_items is null.
WCAPI_SDE_TURSO_URL=
WCAPI_SDE_TURSO_AUTH_TOKEN=

# Minutes between pulls (counted from the end of the previous pull).
#WCAPI_SYNC_INTERVAL_MINUTES=5
"""

DEMO_TOKENS = (
    ("alice-frontend", ["DOCTRINES", "MARKETS"]),
    ("bob-sheets", ["MARKETS"]),
    ("status-page", []),
)

_NEVER_RAN = UnitState("inactive", "success", None, None)


def _commit(subject: str, prefix: str = "") -> Commit:
    digest = hashlib.sha1(subject.encode()).hexdigest()
    return Commit(prefix + digest[len(prefix) :], subject)


def _write_settings(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(0o660)


class SimServer:
    """A simulated server: implements `Server` without systemd, git or a network."""

    host = "demo"

    def __init__(self, root: Path, scenario: Scenario | None = None, *, realtime: bool = False):
        # A copy, so changing it mid-run never changes the shared SCENARIOS entry.
        self.scenario = replace(scenario) if scenario else Scenario()
        self.realtime = realtime
        self.restarts: list[tuple[str, ...]] = []
        self.started: list[str] = []
        self.dirty = False
        self.pending_subjects: list[str] | None = None
        self.extra_changed_paths: list[tuple[str, str]] = []

        root.mkdir(parents=True, exist_ok=True)
        self.api_env = root / "esi-api.env"
        self.sync_env = root / "wcapi-sync.env"
        self._seed_settings()

        self._clock = START
        self._wall_origin = time.monotonic()
        self._events: list[tuple[datetime, int, Callable[[], None]]] = []
        self._seq = itertools.count()
        self._lines: list[LogLine] = []
        self._units: dict[str, UnitState] = {}
        self._generation = {API_UNIT: 0, SYNC_UNIT: 0}

        # Commits: _history[0] is the installed version; GitHub's commits are added on the
        # first fetch. HEAD, origin/main and refs/wcapi/previous are indexes into it.
        self._history = [_commit(HEAD_SUBJECT, "a81d251")]
        self._upstream_known = False
        self._head = 0
        self._remote = 0
        self._previous: int | None = None
        self._fetched_at: datetime | None = START - timedelta(minutes=1)
        self._api_version = 0  # the commit the running API was started from
        self._api_up_at = START - SERVICES_UP_FOR

        self._seed_state()

    # The clock and the event list.

    def _advance(self, target: datetime) -> None:
        while self._events and self._events[0][0] <= target:
            at, _, callback = heapq.heappop(self._events)
            self._clock = max(self._clock, at)
            callback()
        self._clock = max(self._clock, target)

    def _catch_up(self) -> None:
        if self.realtime:
            elapsed = time.monotonic() - self._wall_origin
            self._advance(START + timedelta(seconds=elapsed))

    def _after(self, seconds: float, callback: Callable[[], None]) -> None:
        at = self._clock + timedelta(seconds=seconds)
        heapq.heappush(self._events, (at, next(self._seq), callback))

    def _stamp(self) -> datetime:
        """The simulated time, without catching up. Event callbacks use this: catching up
        inside one would run later events first and stamp this one with the wall time."""
        return self._clock.replace(microsecond=0)

    def now(self) -> datetime:
        self._catch_up()
        return self._stamp()

    async def sleep(self, seconds: float) -> None:
        if self.realtime:
            await asyncio.sleep(seconds)
            self._catch_up()
        else:
            self._advance(self._clock + timedelta(seconds=seconds))
            await asyncio.sleep(0)

    # Journal.

    def _append(self, at: datetime, unit: str, message: str, priority: int = 6) -> None:
        cursor = f"sim;i={len(self._lines)}"
        self._lines.append(LogLine(at.replace(microsecond=0), unit, message, priority, cursor))

    def log(self, unit: str, message: str, priority: int = 6) -> None:
        """Add a journal line at the simulated time."""
        self._append(self._clock, unit, message, priority)

    # Starting state.

    def _seed_settings(self) -> None:
        if not self.api_env.exists():
            _write_settings(self.api_env, API_ENV_TEXT)
            for username, features in DEMO_TOKENS:
                tokens.add(self.api_env, username, features)  # the token itself is discarded
        if not self.sync_env.exists():
            _write_settings(self.sync_env, SYNC_ENV_TEXT)
            lines = envfile.read_lines(self.sync_env)
            lines = envfile.set_value(lines, "WCAPI_TURSO_URL", "libsql://wcmkt-demo.turso.io")
            lines = envfile.set_value(lines, "WCAPI_TURSO_AUTH_TOKEN", "demo-read-only-token")
            envfile.write_lines(self.sync_env, lines)

    def _seed_state(self) -> None:
        s = self.scenario
        up_since = START - SERVICES_UP_FOR
        for unit in (API_UNIT, SYNC_UNIT):
            self._units[unit] = UnitState("active", "success", up_since, None)

        seed: list[tuple[datetime, str, str, int]] = [
            (up_since, API_UNIT, f"Started {API_UNIT} - {DESCRIPTIONS[API_UNIT]}.", 6),
            (
                up_since + timedelta(seconds=1),
                API_UNIT,
                "INFO:     Application startup complete.",
                6,
            ),
            (up_since, SYNC_UNIT, f"Started {SYNC_UNIT} - {DESCRIPTIONS[SYNC_UNIT]}.", 6),
        ]
        last_pull = START - timedelta(minutes=23 if s.sync_stale else 2)
        pull = last_pull
        while pull > up_since + timedelta(seconds=3):
            seed.append((pull, SYNC_UNIT, PULL_OK, 6))
            pull -= timedelta(seconds=PULL_INTERVAL)
        seed.append((up_since + timedelta(seconds=3), SYNC_UNIT, PULL_OK, 6))

        if s.interrupted:
            self._history += self._upstream_commits()
            self._upstream_known = True
            self._head = self._remote = len(self._history) - 1
            self._previous = 0
            self._fetched_at = START - timedelta(minutes=11)
            finished = START - timedelta(minutes=10)
            began = finished - timedelta(seconds=11)
            self._units[UPDATE_UNIT] = UnitState("inactive", "success", None, finished)
            head = self._history[self._head]
            seed += [
                (began, UPDATE_UNIT, f"Starting {UPDATE_UNIT} - {DESCRIPTIONS[UPDATE_UNIT]}...", 6),
                (began + timedelta(seconds=3), UPDATE_UNIT, f"HEAD is now at {head.short}", 6),
                (
                    finished,
                    UPDATE_UNIT,
                    f"Finished {UPDATE_UNIT} - {DESCRIPTIONS[UPDATE_UNIT]}.",
                    6,
                ),
            ]

        for at, unit, message, priority in sorted(seed, key=lambda item: item[0]):
            self._append(at, unit, message, priority)

        if not s.sync_stale:
            self._schedule_pull(SYNC_UNIT, 0, (last_pull - START).total_seconds() + PULL_INTERVAL)

    def push(self, subject: str) -> None:
        """A new commit lands on GitHub main; the next fetch sees it."""
        if not self._upstream_known:
            self._history += self._upstream_commits()
            self._upstream_known = True
        self._history.append(_commit(subject))

    def _upstream_commits(self) -> list[Commit]:
        if self.pending_subjects is not None:
            subjects = list(self.pending_subjects)
        else:
            subjects = list(PENDING_SUBJECTS[: max(0, self.scenario.pending)])
        commits = [_commit(subject) for subject in subjects]
        if commits:
            commits[-1] = _commit(subjects[-1], "4c2e9f0")
        return commits

    # Units.

    def _set(self, unit: str, **changes: object) -> None:
        self._units[unit] = replace(self._units.get(unit, _NEVER_RAN), **changes)

    def _begin(self, unit: str) -> None:
        """A one-shot unit starts. Like systemd, it never gets an ActiveEnterTimestamp:
        `active_since` stays None and `finished_at` is its only timestamp."""
        self._set(unit, active_state="activating", result="success", active_since=None)
        self.log(unit, f"Starting {unit} - {DESCRIPTIONS[unit]}...")

    def _finish(self, unit: str, ok: bool) -> None:
        if ok:
            self._set(unit, active_state="inactive", result="success", finished_at=self._stamp())
            self.log(unit, f"Finished {unit} - {DESCRIPTIONS[unit]}.")
        else:
            self._set(unit, active_state="failed", result="exit-code", finished_at=self._stamp())
            self.log(unit, f"{unit}: Main process exited, code=exited, status=1/FAILURE", 4)
            self.log(unit, f"{unit}: Failed with result 'exit-code'.", 4)
            self.log(unit, f"Failed to start {unit} - {DESCRIPTIONS[unit]}.", 3)

    def _api_down(self) -> bool:
        s = self.scenario
        return (s.api_down_after_update and self._api_version != 0) or (
            s.api_down_after_env_change and self._env_changed()
        )

    def _env_changed(self, path: Path | None = None) -> bool:
        path = path or self.api_env
        backup = envfile.backup_path(path)
        if not backup.exists():
            return False
        return path.read_bytes() != backup.read_bytes()

    def _launch(self, unit: str) -> None:
        """A service process starts now."""
        self._generation[unit] += 1
        generation = self._generation[unit]
        self._set(unit, active_state="active", result="success", active_since=self._stamp())
        self.log(unit, f"Started {unit} - {DESCRIPTIONS[unit]}.")
        if unit == API_UNIT:
            self._api_version = self._head
            self._api_up_at = self._clock + timedelta(seconds=1)
            if self._api_down():
                self._after(5, lambda: self._crash_api(generation))
            else:
                self._after(1, lambda: self._api_started(generation))
        else:
            self._schedule_pull(unit, generation, 3)

    def _current(self, unit: str, generation: int) -> bool:
        return self._generation[unit] == generation and self._units[unit].active_state == "active"

    def _api_started(self, generation: int) -> None:
        if self._current(API_UNIT, generation):
            self.log(API_UNIT, "INFO:     Application startup complete.")

    def _crash_api(self, generation: int) -> None:
        if not self._current(API_UNIT, generation):
            return
        self.log(API_UNIT, STARTUP_FAILED)
        self._set(API_UNIT, active_state="failed", result="exit-code", finished_at=self._stamp())
        self.log(API_UNIT, f"{API_UNIT}: Failed with result 'exit-code'.", 4)

    def _schedule_pull(self, unit: str, generation: int, delay: float) -> None:
        def pull() -> None:
            if self._current(unit, generation):
                failing = self.scenario.sync_down_after_env_change and self._env_changed(
                    self.sync_env
                )
                self.log(unit, PULL_FAILED if failing else PULL_OK)
                self._schedule_pull(unit, generation, PULL_INTERVAL)

        self._after(delay, pull)

    def _fetch_done(self) -> None:
        if self.scenario.fetch_fails:
            self.log(FETCH_UNIT, "ssh: Could not resolve hostname github.com: Temporary failure")
            self._finish(FETCH_UNIT, False)
            return
        if not self._upstream_known:
            self._history += self._upstream_commits()
            self._upstream_known = True
        self._remote = len(self._history) - 1
        self._fetched_at = self._stamp()
        head, remote = self._history[self._head], self._history[self._remote]
        if remote != head:
            self.log(FETCH_UNIT, f"   {head.short}..{remote.short}  main       -> origin/main")
        self._finish(FETCH_UNIT, True)

    def _deploy(self, unit: str, rollback: bool) -> None:
        """wcapi-update or wcapi-rollback: download (3 s), packages (8 s), then wcapi-apply."""
        self._begin(unit)
        if rollback:
            target = self._head if self._previous is None else self._previous
        else:
            target = self._remote

        def fails(step: str) -> bool:
            return not rollback and self.scenario.fail_step == step

        def download() -> None:
            if fails("download"):
                self.log(
                    unit, "fatal: unable to access 'https://github.com/': Could not resolve host"
                )
                self._finish(unit, False)
                return
            if not rollback:
                # Like the unit: refs/wcapi/previous moves only once the download has worked.
                self._previous = self._head
            self._head = target
            self.log(unit, f"HEAD is now at {self._history[target].short}")
            self._after(8, packages)

        def packages() -> None:
            if fails("packages"):
                self.log(unit, "error: Failed to download distribution: connection reset", 3)
                self._finish(unit, False)
                return
            self.log(unit, "Installed 2 packages in 1.2s")
            self._finish(unit, True)
            self._apply(can_fail=not rollback)

        self._after(3, download)

    def _apply(self, can_fail: bool = True) -> None:
        """wcapi-apply: 3 s, then both services restart."""
        self._begin(APPLY_UNIT)

        def done() -> None:
            if can_fail and self.scenario.fail_step == "apply":
                self.log(APPLY_UNIT, "install: cannot create regular file: Permission denied", 3)
                self._finish(APPLY_UNIT, False)
                return
            self._launch(SYNC_UNIT)
            self._launch(API_UNIT)
            self._finish(APPLY_UNIT, True)

        self._after(3, done)

    # The Server interface.

    async def preflight(self) -> Preflight:
        s = self.scenario
        return Preflight(
            settings_writable=s.missing != "settings" and not s.stale_session,
            journal_readable=s.missing != "journal",
            git_readable=s.missing != "git",
            in_group=True,
            session_has_group=not s.stale_session,
        )

    async def unit(self, name: str) -> UnitState:
        self._catch_up()
        return self._units.get(name, _NEVER_RAN)

    async def start(self, unit: str) -> None:
        self._catch_up()
        if self.scenario.not_permitted:
            raise NotPermitted(unit)
        if unit not in DESCRIPTIONS:
            raise ServerError(f"Unit {unit} not found.")
        self.started.append(unit)
        state = self._units.get(unit, _NEVER_RAN).active_state
        if state == "activating" or (unit in self._generation and state == "active"):
            return  # systemd joins the job that is already running
        if unit == FETCH_UNIT:
            self._begin(FETCH_UNIT)
            self._after(2, self._fetch_done)
        elif unit in (UPDATE_UNIT, ROLLBACK_UNIT):
            self._deploy(unit, rollback=unit == ROLLBACK_UNIT)
        elif unit == APPLY_UNIT:
            self._apply()
        else:
            self._launch(unit)

    async def start_and_wait(self, unit: str) -> bool:
        await self.start(unit)
        while self._units.get(unit, _NEVER_RAN).active_state == "activating":
            await self.sleep(0.5)
        return self._units.get(unit, _NEVER_RAN).result == "success"

    async def restart(self, units: Sequence[str]) -> None:
        self._catch_up()
        if self.scenario.not_permitted:
            raise NotPermitted(", ".join(units))
        for unit in units:
            if unit not in self._generation:
                raise ServerError(f"Can't restart {unit}.")
        self.restarts.append(tuple(units))
        for unit in units:
            self._generation[unit] += 1  # the old process's pending events no longer apply
            self._set(unit, active_state="activating")
            self._after(2, lambda unit=unit: self._launch(unit))
        await self.sleep(2)

    async def journal(
        self,
        units: Sequence[str],
        *,
        since: datetime | None = None,
        after: str | None = None,
        limit: int = 500,
        errors_only: bool = False,
    ) -> list[LogLine]:
        self._catch_up()
        first = 0
        if after is not None:
            try:
                first = int(after.rpartition("=")[2]) + 1
            except ValueError:
                raise ServerError(f"Not a journal cursor: {after!r}") from None
        lines = [
            line
            for line in self._lines[first:]
            if line.unit in units
            and (since is None or line.at >= since)
            and (not errors_only or is_error(line))
        ]
        return lines[max(0, len(lines) - limit) :] if limit > 0 else []

    async def last_line(self, unit: str, text: str) -> LogLine | None:
        self._catch_up()
        for line in reversed(self._lines):
            if line.unit == unit and text in line.message:
                return line
        return None

    async def git(self) -> GitState:
        self._catch_up()
        pending = tuple(self._history[self._head + 1 : self._remote + 1])
        changed: list[tuple[str, str]] = []
        if pending:
            if self.scenario.service_file_change:
                changed.append(("M", "deploy/esi-api.service"))
            changed.append(("M", "src/wcapi/admin/app.py"))
            changed += self.extra_changed_paths
        return GitState(
            head=self._history[self._head],
            remote=self._history[self._remote],
            pending=pending,
            changed_paths=tuple(changed),
            dirty=self.dirty,
            fetched_at=self._fetched_at,
            has_previous=self._previous is not None and self._previous != self._head,
        )

    async def api_status(self) -> int | None:
        self._catch_up()
        if self._units[API_UNIT].active_state != "active":
            return None
        if self._clock < self._api_up_at or self._api_down():
            return None
        return 401


if TYPE_CHECKING:
    _: Server = SimServer(Path("."))
