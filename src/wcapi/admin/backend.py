"""The one interface the admin tool uses to reach the machine, and the data it returns.

`Server` is implemented by the real server backend and by `wcapi.admin.sim.SimServer`, which
backs `--demo` and the tests.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

API_UNIT, SYNC_UNIT = "esi-api.service", "wcapi-sync.service"
FETCH_UNIT, UPDATE_UNIT = "wcapi-fetch.service", "wcapi-update.service"
ROLLBACK_UNIT, APPLY_UNIT = "wcapi-rollback.service", "wcapi-apply.service"
PLAIN_NAMES = {API_UNIT: "API", SYNC_UNIT: "Data sync"}


class NotPermitted(Exception):
    """polkit refused a start or restart."""


class ServerError(Exception):
    """Any other failed command: a one-line summary plus the command's output."""

    def __init__(self, summary: str, details: str = ""):
        super().__init__(summary)
        self.summary = summary
        self.details = details


@dataclass(frozen=True)
class UnitState:
    active_state: str  # active | inactive | activating | deactivating | failed
    result: str  # "success" or systemd's failure word
    active_since: datetime | None  # ActiveEnterTimestamp
    finished_at: datetime | None  # InactiveEnterTimestamp


@dataclass(frozen=True)
class Commit:
    sha: str  # 40 characters
    subject: str

    @property
    def short(self) -> str:
        return self.sha[:7]


@dataclass(frozen=True)
class GitState:
    head: Commit
    remote: Commit | None  # origin/main as of the last fetch
    pending: tuple[Commit, ...]  # HEAD..origin/main, oldest first
    changed_paths: tuple[tuple[str, str], ...]  # (status letter, path) between HEAD and origin/main
    dirty: bool  # tracked files have local changes
    fetched_at: datetime | None
    has_previous: bool  # refs/wcapi/previous exists and differs from HEAD


@dataclass(frozen=True)
class LogLine:
    at: datetime
    unit: str
    message: str
    priority: int  # syslog priority, 6 when unknown
    cursor: str


@dataclass(frozen=True)
class Preflight:
    settings_writable: bool
    journal_readable: bool
    git_readable: bool
    in_group: bool  # the account is a member of wcapi-admin
    session_has_group: bool  # this session's groups include it

    @property
    def problem(self) -> str | None:
        """The first thing that stops the tool working, as one sentence, or None."""
        if self.in_group and not self.session_has_group:
            return "Disconnect and reconnect to finish setup."
        if not self.in_group:
            return "Setup incomplete: this account is not in the wcapi-admin group."
        if not self.settings_writable:
            return "Setup incomplete: the settings directory /etc/wcapi is not writable."
        if not self.journal_readable:
            return "Setup incomplete: the service logs are not readable."
        if not self.git_readable:
            return "Setup incomplete: the installed version in /opt/esi-api/app is not readable."
        return None


# The text half of "Errors only": the Python services log errors at journal priority 6, so
# priority alone would hide them. The same pattern goes to journalctl --grep (PCRE2).
ERROR_PATTERN = r"\b(ERROR|CRITICAL)\b|Traceback \(most recent call last\)"
_ERROR_TEXT = re.compile(ERROR_PATTERN)
ERROR_PRIORITIES = "0..3"  # emerg to err


def is_error(line: LogLine) -> bool:
    return line.priority <= 3 or _ERROR_TEXT.search(line.message) is not None


class Server(Protocol):
    host: str
    api_env: Path
    sync_env: Path

    def now(self) -> datetime:
        """Timezone-aware UTC, whole seconds."""
        ...

    async def sleep(self, seconds: float) -> None: ...

    async def preflight(self) -> Preflight: ...

    async def unit(self, name: str) -> UnitState: ...

    async def start(self, unit: str) -> None:
        """Return once the job is queued."""
        ...

    async def start_and_wait(self, unit: str) -> bool:
        """Start a one-shot unit and return when it has finished: True when it succeeded,
        False when it failed. Only for short jobs (the GitHub check)."""
        ...

    async def restart(self, units: Sequence[str]) -> None:
        """Return when systemd has restarted them."""
        ...

    async def journal(
        self,
        units: Sequence[str],
        *,
        since: datetime | None = None,
        after: str | None = None,
        limit: int = 500,
        errors_only: bool = False,
    ) -> list[LogLine]:
        """The newest `limit` lines, oldest first. With `errors_only`, only lines `is_error`
        accepts, chosen before the limit is applied."""
        ...

    async def last_line(self, unit: str, text: str) -> LogLine | None: ...

    async def git(self) -> GitState: ...

    async def api_status(self) -> int | None:
        """HTTP status of /api/freshness with no token, or None when nothing answers."""
        ...
