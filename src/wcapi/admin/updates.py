"""Pure rules that turn unit states and git state into progress, notices and file lists."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from wcapi.admin.backend import GitState, UnitState

STEPS = (
    "Download the new version",
    "Install packages",
    "Install service files",
    "Restart services",
    "Check that the API answers",
)
StepState = Literal["waiting", "running", "done", "failed"]


@dataclass(frozen=True)
class UpdateSnapshot:
    started_at: datetime
    start_head: str  # HEAD sha when the job was started
    head: str
    job: UnitState  # wcapi-update or wcapi-rollback
    apply: UnitState
    api: UnitState
    sync: UnitState


def _finished_since(unit: UnitState, moment: datetime) -> bool:
    return (
        unit.active_state != "activating"
        and unit.finished_at is not None
        and unit.finished_at >= moment
    )


def _bad(unit: UnitState) -> bool:
    return unit.active_state == "failed" or unit.result != "success"


def _restarted_since(unit: UnitState, moment: datetime) -> bool:
    return unit.active_since is not None and unit.active_since >= moment


def progress(s: UpdateSnapshot) -> tuple[StepState, StepState, StepState, StepState]:
    head_changed = s.head != s.start_head
    job_end = s.job.finished_at
    if job_end is None or not _finished_since(s.job, s.started_at):
        if head_changed:
            return ("done", "running", "waiting", "waiting")
        return ("running", "waiting", "waiting", "waiting")
    if _bad(s.job):
        if head_changed:
            return ("done", "failed", "waiting", "waiting")
        return ("failed", "waiting", "waiting", "waiting")
    restarted = _restarted_since(s.api, job_end) or _restarted_since(s.sync, job_end)
    if _finished_since(s.apply, job_end):
        if _bad(s.apply):
            return (
                ("done", "done", "done", "failed")
                if restarted
                else ("done", "done", "failed", "waiting")
            )
        return ("done", "done", "done", "done")
    if restarted:
        return ("done", "done", "done", "running")
    return ("done", "done", "running", "waiting")


def units_finished(s: UpdateSnapshot) -> bool:
    return all(step == "done" for step in progress(s))


def units_failed(s: UpdateSnapshot) -> bool:
    return any(step == "failed" for step in progress(s))


# Refreshes in a row in which the API did not answer before Home says so. Home refreshes every
# 3 seconds, so an ordinary restart (about 2 seconds) never reaches it.
API_SILENT_REFRESHES = 2


def api_misses(
    previous: int, *, status: int | None, update: UnitState, rollback: UnitState, apply: UnitState
) -> int:
    """The count of refreshes in a row in which the API did not answer with 401 while no update
    or put-back ran, given the count before this refresh. Any state of the API unit counts: one
    that crashes at start sits in "activating" between attempts."""
    if status == 401 or "activating" in (
        update.active_state,
        rollback.active_state,
        apply.active_state,
    ):
        return 0
    return previous + 1


@dataclass(frozen=True)
class Notice:
    text: str
    action: Literal[None, "watch", "rollback", "restart", "update"]


def home_notices(
    *,
    now: datetime,
    update: UnitState,
    rollback: UnitState,
    apply: UnitState,
    api: UnitState,
    sync: UnitState,
    git: GitState,
    last_pull: datetime | None,
    interval_minutes: float,
    api_misses: int,
) -> list[Notice]:
    notices: list[Notice] = []
    undo = "rollback" if git.has_previous else None
    if api_misses >= API_SILENT_REFRESHES:
        notices.append(Notice("The API is not answering.", undo or "restart"))
    if "activating" in (update.active_state, rollback.active_state, apply.active_state):
        notices.append(Notice("An update is in progress.", "watch"))
    else:
        jobs = {
            name: unit
            for name, unit in (("update", update), ("rollback", rollback))
            if unit.finished_at is not None
        }
        latest_name = (
            max(jobs, key=lambda name: jobs[name].finished_at or datetime.min) if jobs else None
        )
        latest = jobs[latest_name] if latest_name is not None else None
        job_end = latest.finished_at if latest is not None else None
        apply_failed_after = _bad(apply) and (
            apply.finished_at is None or job_end is None or apply.finished_at >= job_end
        )
        if latest is not None and _bad(latest) and latest_name == "update" and git.pending:
            # It stopped before HEAD reached origin/main (no download, or a local change), so
            # putting back would go one version further back than what runs now.
            notices.append(Notice("The last update failed. Nothing was changed.", None))
        elif (latest is not None and _bad(latest)) or apply_failed_after:
            notices.append(Notice("The last update failed.", undo))
        elif job_end is not None:
            if not _finished_since(apply, job_end):
                notices.append(Notice("The last update did not finish.", undo))
            elif any(u.active_since is not None and u.active_since < job_end for u in (api, sync)):
                notices.append(
                    Notice("The services are still running the older version.", "restart")
                )
    n = len(git.pending)
    if n:
        noun = "change is" if n == 1 else "changes are"
        notices.append(Notice(f"{n} {noun} ready to install", "update"))
    if last_pull is None:
        notices.append(Notice("Data sync has not pulled successfully since it started", None))
    else:
        age = (now - last_pull).total_seconds()
        if age > 3 * interval_minutes * 60:
            notices.append(
                Notice(f"Data sync has not pulled successfully for {int(age // 60)} minutes", None)
            )
    return notices


def _service_files(changed_paths: Sequence[tuple[str, str]]) -> list[tuple[str, str]]:
    return [
        (status, path)
        for status, path in changed_paths
        if status in ("M", "A")
        and path.startswith("deploy/")
        and "/" not in path[len("deploy/") :]
        and path.endswith(".service")
    ]


def service_file_changes(changed_paths: Sequence[tuple[str, str]]) -> list[str]:
    return [path[len("deploy/") :] for _, path in _service_files(changed_paths)]


def manual_steps(changed_paths: Sequence[tuple[str, str]]) -> list[str]:
    added_services = {path for status, path in _service_files(changed_paths) if status == "A"}
    steps: list[str] = []
    for _, path in changed_paths:
        if not path.startswith("deploy/"):
            continue
        name = path.rsplit("/", 1)[-1]
        if (
            name in ("Caddyfile", "wcapi-setup.sh")
            or name.endswith(".rules")
            or path in added_services
        ):
            steps.append(path)
    return steps


def tool_changed(changed_paths: Sequence[tuple[str, str]]) -> bool:
    return any(p.startswith("src/wcapi/admin/") or p == "uv.lock" for _, p in changed_paths)
