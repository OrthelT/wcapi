"""The real server backend: systemd, journald, git and the local API on the production machine."""

import asyncio
import contextlib
import grp
import http.client
import json
import os
import pwd
import re
import socket
import urllib.error
import urllib.request
from collections.abc import Awaitable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from wcapi.admin.backend import (
    API_UNIT,
    ERROR_PATTERN,
    ERROR_PRIORITIES,
    Commit,
    GitState,
    LogLine,
    NotPermitted,
    Preflight,
    ServerError,
    UnitState,
)
from wcapi.api.access_log import HEALTH_CHECK_USER_AGENT

if TYPE_CHECKING:
    from wcapi.admin.backend import Server

COMMAND_TIMEOUT = 60.0
# A blocking start waits for the job itself: above wcapi-fetch.service's TimeoutStartSec=60.
JOB_TIMEOUT = 90.0
ADMIN_GROUP = "wcapi-admin"
PREVIOUS_REF = "refs/wcapi/previous"
SHOW_PROPERTIES = "ActiveState,Result,ActiveEnterTimestamp,InactiveEnterTimestamp"
REFUSED = ("Interactive authentication required", "Access denied")
# How systemctl says that a job it waited for failed, e.g. "Job for wcapi-fetch.service failed
# because the control process exited with error code."
JOB_FAILED = "Job for "


@dataclass(frozen=True)
class Completed:
    code: int
    out: str
    err: str


class Runner(Protocol):
    def __call__(
        self, argv: Sequence[str], *, time_limit: float | None = None
    ) -> Awaitable[Completed]: ...


async def run_command(argv: Sequence[str], *, time_limit: float | None = None) -> Completed:
    """Run one command, capturing its output. Kills it after `time_limit` seconds
    (COMMAND_TIMEOUT when not given)."""
    try:
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except (OSError, ValueError) as error:
        raise ServerError(
            "The command could not be started.", f"{' '.join(argv)}: {error}"
        ) from error
    try:
        limit = COMMAND_TIMEOUT if time_limit is None else time_limit
        out, err = await asyncio.wait_for(process.communicate(), limit)
    except TimeoutError:
        await _reap(process)
        raise ServerError("The server did not answer in time.", " ".join(argv)) from None
    except BaseException:
        await asyncio.shield(_reap(process))
        raise
    return Completed(
        process.returncode if process.returncode is not None else -1,
        out.decode("utf-8", errors="replace"),
        err.decode("utf-8", errors="replace"),
    )


async def _reap(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
    await process.wait()


def _timestamp(value: str) -> datetime | None:
    if not value.startswith("@"):
        return None
    try:
        return datetime.fromtimestamp(int(value[1:]), UTC)
    except (ValueError, OverflowError, OSError):
        return None


def parse_unit(text: str) -> UnitState:
    values: dict[str, str] = {}
    for line in text.splitlines():
        key, _, value = line.partition("=")
        values[key] = value.strip()
    return UnitState(
        active_state=values.get("ActiveState", ""),
        result=values.get("Result") or "success",
        active_since=_timestamp(values.get("ActiveEnterTimestamp", "")),
        finished_at=_timestamp(values.get("InactiveEnterTimestamp", "")),
    )


def _message(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return bytes(b for b in value if isinstance(b, int) and 0 <= b < 256).decode(
            "utf-8", errors="replace"
        )
    return str(value)


def _priority(value: object) -> int:
    if isinstance(value, bool):
        return 6
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return 6
    return 6


def parse_journal(text: str) -> list[LogLine]:
    lines: list[LogLine] = []
    for raw in text.splitlines():
        try:
            entry = json.loads(raw)
            if not isinstance(entry, dict):
                continue
            at = datetime.fromtimestamp(int(entry["__REALTIME_TIMESTAMP"]) / 1_000_000, UTC)
        except (ValueError, KeyError, TypeError, OverflowError, OSError):
            continue
        unit = entry.get("UNIT") or entry.get("_SYSTEMD_UNIT") or ""
        lines.append(
            LogLine(
                at=at,
                unit=str(unit),
                message=_message(entry.get("MESSAGE")),
                priority=_priority(entry.get("PRIORITY", 6)),
                cursor=str(entry.get("__CURSOR", "")),
            )
        )
    return lines


def parse_commits(text: str) -> tuple[Commit, ...]:
    commits = []
    for line in text.splitlines():
        sha, sep, subject = line.partition("\x00")
        if sep:
            commits.append(Commit(sha, subject))
    return tuple(commits)


def parse_name_status(text: str) -> tuple[tuple[str, str], ...]:
    changes = []
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            changes.append((parts[0][:1], parts[-1]))
    return tuple(changes)


class RealServer:
    def __init__(
        self,
        *,
        app_dir: Path = Path("/opt/esi-api/app"),
        env_dir: Path = Path("/etc/wcapi"),
        run: Runner = run_command,
        api_url: str = "http://127.0.0.1:8000/api/freshness",
    ):
        self.app_dir, self.env_dir, self.api_url = app_dir, env_dir, api_url
        self._run = run
        self.host = socket.gethostname()
        self.api_env = env_dir / "esi-api.env"
        self.sync_env = env_dir / "wcapi-sync.env"

    def now(self) -> datetime:
        return datetime.now(UTC).replace(microsecond=0)

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)

    async def _git(self, *args: str) -> Completed:
        return await self._run(["git", "-C", str(self.app_dir), *args])

    async def preflight(self) -> Preflight:
        journal = await self._run(
            ["journalctl", "--no-pager", "-n", "1", "-u", API_UNIT, "-o", "json"]
        )
        head = await self._git("rev-parse", "HEAD")
        try:
            group = grp.getgrnam(ADMIN_GROUP)
            user = pwd.getpwuid(os.getuid()).pw_name
            in_group = user in group.gr_mem
            session_has_group = group.gr_gid in os.getgroups()
        except KeyError:
            in_group = session_has_group = False
        return Preflight(
            settings_writable=os.access(self.env_dir, os.W_OK),
            journal_readable=journal.code == 0 and "insufficient permissions" not in journal.err,
            git_readable=head.code == 0,
            in_group=in_group,
            session_has_group=session_has_group,
        )

    async def unit(self, name: str) -> UnitState:
        done = await self._run(
            ["systemctl", "show", name, "--timestamp=unix", "-p", SHOW_PROPERTIES]
        )
        if done.code != 0:
            raise ServerError("The service status could not be read.", done.err)
        return parse_unit(done.out)

    def _check_change(self, done: Completed) -> None:
        if done.code == 0:
            return
        if any(text in done.err for text in REFUSED):
            raise NotPermitted(done.err)
        raise ServerError("The server refused the request.", done.err)

    async def start(self, unit: str) -> None:
        self._check_change(
            await self._run(["systemctl", "--no-ask-password", "--no-block", "start", unit])
        )

    async def start_and_wait(self, unit: str) -> bool:
        done = await self._run(
            ["systemctl", "--no-ask-password", "start", unit], time_limit=JOB_TIMEOUT
        )
        if done.code != 0 and JOB_FAILED in done.err:
            return False
        self._check_change(done)
        return True

    async def restart(self, units: Sequence[str]) -> None:
        self._check_change(await self._run(["systemctl", "--no-ask-password", "restart", *units]))

    async def journal(
        self,
        units: Sequence[str],
        *,
        since: datetime | None = None,
        after: str | None = None,
        limit: int = 500,
        errors_only: bool = False,
    ) -> list[LogLine]:
        argv = ["journalctl", "--no-pager", "--all", "-o", "json", "-n", str(limit)]
        for unit in units:
            argv += ["-u", unit]
        if since is not None:
            argv += ["--since", f"@{int(since.timestamp())}"]
        if after is not None:
            argv += ["--after-cursor", after]
        if not errors_only:
            return await self._read_journal(argv)
        # The error rule has two halves journalctl cannot combine in one call: a priority and a
        # text match. Each call keeps its newest `limit`; together they hold the newest `limit`.
        by_priority = await self._read_journal([*argv, "-p", ERROR_PRIORITIES])
        by_text = await self._read_journal(
            [*argv, "--case-sensitive=yes", "--grep", ERROR_PATTERN], grep=True
        )
        merged = {line.cursor: line for line in (*by_priority, *by_text)}
        # --grep with -n may list newest first; time order puts both halves right.
        lines = sorted(merged.values(), key=lambda line: line.at)
        return lines[-limit:] if limit > 0 else []

    async def _read_journal(self, argv: list[str], *, grep: bool = False) -> list[LogLine]:
        done = await self._run(argv)
        if done.code != 0:
            if grep and not done.out.strip() and not done.err.strip():
                return []  # --grep with no match exits 1 silently
            raise ServerError("The service logs could not be read.", done.err)
        return parse_journal(done.out)

    async def last_line(self, unit: str, text: str) -> LogLine | None:
        done = await self._run(
            [
                "journalctl",
                "--no-pager",
                "--all",
                "-o",
                "json",
                "-n",
                "1",
                "-u",
                unit,
                "--grep",
                re.escape(text),
            ]  # fmt: skip
        )
        if done.code != 0:
            if not done.out.strip() and not done.err.strip():
                return None  # --grep with no match exits 1 silently
            raise ServerError("The service logs could not be read.", done.err)
        lines = parse_journal(done.out)
        return lines[-1] if lines else None

    async def git(self) -> GitState:
        head_done = await self._git("log", "-1", "--format=%H%x00%s", "HEAD")
        heads = parse_commits(head_done.out) if head_done.code == 0 else ()
        if not heads:
            raise ServerError("The installed version could not be read.", head_done.err)
        head = heads[0]

        remote: Commit | None = None
        pending: tuple[Commit, ...] = ()
        changed: tuple[tuple[str, str], ...] = ()
        remote_done = await self._git("log", "-1", "--format=%H%x00%s", "origin/main")
        remote_commits = parse_commits(remote_done.out) if remote_done.code == 0 else ()
        if remote_commits:
            remote = remote_commits[0]
            log = await self._git("log", "--reverse", "--format=%H%x00%s", "HEAD..origin/main")
            diff = await self._git("diff", "--name-status", "HEAD", "origin/main")
            if log.code == 0 and diff.code == 0:
                pending, changed = parse_commits(log.out), parse_name_status(diff.out)
            else:
                remote = None

        quiet = await self._git("diff", "--quiet", "HEAD")
        if quiet.code not in (0, 1):
            raise ServerError("The installed version could not be read.", quiet.err)

        previous = await self._git("rev-parse", "--verify", "--quiet", PREVIOUS_REF)
        has_previous = previous.code == 0 and previous.out.strip() != head.sha

        try:
            mtime = (self.app_dir / ".git" / "FETCH_HEAD").stat().st_mtime
            fetched_at: datetime | None = datetime.fromtimestamp(mtime, UTC).replace(microsecond=0)
        except OSError:
            fetched_at = None
        return GitState(
            head=head,
            remote=remote,
            pending=pending,
            changed_paths=changed,
            dirty=quiet.code == 1,
            fetched_at=fetched_at,
            has_previous=has_previous,
        )

    async def api_status(self) -> int | None:
        def fetch() -> int | None:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                request = urllib.request.Request(
                    self.api_url, headers={"User-Agent": HEALTH_CHECK_USER_AGENT}
                )
                with opener.open(request, timeout=3) as response:
                    return response.status
            except urllib.error.HTTPError as error:
                return error.code
            except (OSError, http.client.HTTPException):
                return None

        return await asyncio.to_thread(fetch)


if TYPE_CHECKING:
    _: Server = RealServer()
