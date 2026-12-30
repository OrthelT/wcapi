"""Health checks run after a restart, and the write-restart-check flow the screens share."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from wcapi import envfile
from wcapi.admin.backend import API_UNIT, SYNC_UNIT, NotPermitted, Server, is_error

API_TIMEOUT, SYNC_TIMEOUT, POLL = 30.0, 90.0, 0.5
DETAIL_LINES = 15
# wcapi.sync.main logs "pull ok market=... changed=... in ...s" after every pull that worked. Only
# the primary market counts: another market's pulls must not hide that its data is out of date.
PULL_OK = "pull ok market=primary"


@dataclass(frozen=True)
class HealthResult:
    ok: bool
    summary: str  # one plain sentence (two when two services were checked)
    details: tuple[str, ...] = ()  # last log lines, oldest first


async def _failure(server: Server, unit: str, since: datetime, summary: str) -> HealthResult:
    lines = await server.journal([unit], since=since, limit=DETAIL_LINES)
    return HealthResult(False, summary, tuple(line.message for line in lines))


async def check_api(server: Server, *, since: datetime) -> HealthResult:
    for _ in range(int(API_TIMEOUT / POLL)):
        state = await server.unit(API_UNIT)
        if state.active_state == "failed":
            return await _failure(server, API_UNIT, since, "The API stopped right after starting.")
        if state.active_state == "active" and await server.api_status() == 401:
            return HealthResult(True, "The API is running and answering.")
        await server.sleep(POLL)
    return await _failure(server, API_UNIT, since, "The API did not answer within 30 seconds.")


async def check_sync(server: Server, *, since: datetime) -> HealthResult:
    for _ in range(int(SYNC_TIMEOUT / POLL)):
        state = await server.unit(SYNC_UNIT)
        if state.active_state == "failed":
            return await _failure(
                server, SYNC_UNIT, since, "The data sync stopped right after starting."
            )
        lines = await server.journal([SYNC_UNIT], since=since)
        if any(is_error(line) for line in lines):
            return await _failure(server, SYNC_UNIT, since, "The data sync reported an error.")
        if state.active_state == "active" and any(PULL_OK in line.message for line in lines):
            return HealthResult(True, "The data sync is running and pulled successfully.")
        await server.sleep(POLL)
    return await _failure(
        server, SYNC_UNIT, since, "The data sync has not pulled successfully within 90 seconds."
    )


async def check_units(server: Server, units: Sequence[str], *, since: datetime) -> HealthResult:
    results = []
    if API_UNIT in units:
        results.append(await check_api(server, since=since))
    if SYNC_UNIT in units:
        results.append(await check_sync(server, since=since))
    return HealthResult(
        all(r.ok for r in results),
        " ".join(r.summary for r in results),
        tuple(line for r in results for line in r.details),
    )


async def restart_and_check(server: Server, units: Sequence[str]) -> HealthResult:
    since = server.now()
    await server.restart(units)
    return await check_units(server, units, since=since)


async def healthy_now(server: Server, units: Sequence[str]) -> bool:
    """One immediate look, no waiting: are these units up and working right now? The API must
    answer; the data sync must have pulled since it started, because with a wrong credential it
    stays active and only logs failed pulls."""
    for unit in units:
        state = await server.unit(unit)
        if state.active_state != "active":
            return False
        if unit == API_UNIT and await server.api_status() != 401:
            return False
        if unit == SYNC_UNIT:
            pull = await server.last_line(SYNC_UNIT, PULL_OK)
            if pull is None or state.active_since is None or pull.at < state.active_since:
                return False
    return True


async def apply_and_check[T](
    server: Server, files: Sequence[Path], units: Sequence[str], write: Callable[[], T]
) -> tuple[T, HealthResult]:
    # The backup is what "put back" restores. Keep it when an earlier attempt failed (the
    # units are not healthy); otherwise follow the file, which may have been changed by hand.
    healthy = await healthy_now(server, units)
    for path in files:
        if not envfile.backup_path(path).exists():
            envfile.ensure_backup(path)
        elif healthy:
            envfile.refresh_backup(path)
    originals = {path: envfile.read_lines(path) for path in files}
    value = write()
    try:
        result = await restart_and_check(server, units)
    except NotPermitted:
        # Nothing was restarted, so the change never took effect: leave no trace of it.
        for path, lines in originals.items():
            envfile.write_lines(path, lines)
        raise
    if result.ok:
        for path in files:
            envfile.refresh_backup(path)
    return value, result


async def put_back(server: Server, files: Sequence[Path], units: Sequence[str]) -> HealthResult:
    for path in files:
        envfile.restore_backup(path)
    return await restart_and_check(server, units)
