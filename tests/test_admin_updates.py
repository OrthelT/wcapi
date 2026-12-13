from datetime import UTC, datetime, timedelta
from typing import Any

from wcapi.admin.backend import Commit, GitState, UnitState
from wcapi.admin.updates import (
    Notice,
    UpdateSnapshot,
    api_misses,
    home_notices,
    manual_steps,
    progress,
    service_file_changes,
    tool_changed,
    units_failed,
    units_finished,
)

T0 = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)


def at(seconds: int) -> datetime:
    return T0 + timedelta(seconds=seconds)


IDLE = UnitState("inactive", "success", None, None)
RUNNING = UnitState("activating", "success", None, None)
OLD = UnitState("active", "success", at(-3600), None)


def done(seconds: int) -> UnitState:
    return UnitState("inactive", "success", None, at(seconds))


def failed(seconds: int) -> UnitState:
    return UnitState("failed", "exit-code", None, at(seconds))


def up(seconds: int) -> UnitState:
    return UnitState("active", "success", at(seconds), None)


def snap(**kw) -> UpdateSnapshot:
    base: dict[str, Any] = dict(
        started_at=T0, start_head="a", head="a", job=RUNNING, apply=IDLE, api=OLD, sync=OLD
    )
    return UpdateSnapshot(**{**base, **kw})


def test_progress_through_a_good_update():
    assert progress(snap()) == ("running", "waiting", "waiting", "waiting")
    assert progress(snap(head="b")) == ("done", "running", "waiting", "waiting")
    assert progress(snap(head="b", job=done(11))) == ("done", "done", "running", "waiting")
    assert progress(snap(head="b", job=done(11), apply=RUNNING, sync=up(12))) == (
        "done",
        "done",
        "done",
        "running",
    )
    final = snap(head="b", job=done(11), apply=done(14), api=up(14), sync=up(13))
    assert progress(final) == ("done", "done", "done", "done")
    assert units_finished(final) and not units_failed(final)


def test_progress_ignores_a_result_from_an_earlier_run():
    assert progress(snap(job=failed(-500))) == ("running", "waiting", "waiting", "waiting")


def test_progress_marks_the_failed_step():
    assert progress(snap(job=failed(2))) == ("failed", "waiting", "waiting", "waiting")
    assert progress(snap(head="b", job=failed(9))) == ("done", "failed", "waiting", "waiting")
    s = snap(head="b", job=done(11), apply=failed(12))
    assert progress(s) == ("done", "done", "failed", "waiting") and units_failed(s)
    assert progress(snap(head="b", job=done(11), apply=failed(13), sync=up(12))) == (
        "done",
        "done",
        "done",
        "failed",
    )


def git(pending: int = 0, previous: bool = True) -> GitState:
    commits = tuple(Commit(f"{i:040x}", f"change {i}") for i in range(pending))
    return GitState(Commit("a" * 40, "head"), None, commits, (), False, None, previous)


def notices(**kw) -> list[Notice]:
    base: dict[str, Any] = dict(
        now=T0,
        update=IDLE,
        rollback=IDLE,
        apply=IDLE,
        api=OLD,
        sync=OLD,
        git=git(),
        last_pull=at(-120),
        interval_minutes=5,
        api_misses=0,
    )
    return home_notices(**{**base, **kw})


def test_no_notices_when_all_is_well():
    assert notices() == []


def test_update_notices():
    assert notices(update=RUNNING) == [Notice("An update is in progress.", "watch")]
    assert notices(update=failed(-600)) == [Notice("The last update failed.", "rollback")]
    assert notices(update=failed(-600), git=git(previous=False)) == [
        Notice("The last update failed.", None)
    ]
    assert notices(update=done(-600)) == [Notice("The last update did not finish.", "rollback")]
    assert notices(update=done(-600), apply=done(-590), api=up(-590), sync=up(-590)) == []
    assert notices(update=done(-600), apply=done(-590), api=up(-590), sync=OLD) == [
        Notice("The services are still running the older version.", "restart")
    ]


def test_a_failed_update_that_changed_nothing_offers_no_put_back():
    # HEAD never reached origin/main: putting back would go one version further back.
    assert notices(update=failed(-600), git=git(1)) == [
        Notice("The last update failed. Nothing was changed.", None),
        Notice("1 change is ready to install", "update"),
    ]
    # A put-back that failed still offers to try again.
    assert notices(update=done(-900), rollback=failed(-600), git=git(1))[0] == Notice(
        "The last update failed.", "rollback"
    )


def test_only_the_latest_job_counts():
    # A failed update stays "failed" in systemd after a successful put-back. Do not report it.
    good_put_back: dict[str, Any] = dict(
        rollback=done(-300), apply=done(-290), api=up(-290), sync=up(-290)
    )
    assert notices(update=failed(-600), **good_put_back) == []
    assert notices(update=failed(-600), rollback=failed(-300)) == [
        Notice("The last update failed.", "rollback")
    ]
    assert notices(update=done(-600), apply=failed(-590)) == [
        Notice("The last update failed.", "rollback")
    ]
    assert notices(update=done(-900), **good_put_back) == []


def test_api_misses_count_only_refreshes_without_an_update_running():
    quiet: dict[str, Any] = dict(update=IDLE, rollback=IDLE, apply=IDLE)
    assert api_misses(0, status=None, **quiet) == 1
    assert api_misses(1, status=503, **quiet) == 2
    assert api_misses(5, status=401, **quiet) == 0
    for unit in ("update", "rollback", "apply"):
        assert api_misses(5, status=None, **{**quiet, unit: RUNNING}) == 0


def test_an_api_that_does_not_answer_twice_in_a_row_is_a_notice():
    assert notices(api_misses=1) == []  # an ordinary restart
    assert notices(api_misses=2) == [Notice("The API is not answering.", "rollback")]
    assert notices(api_misses=3, git=git(previous=False)) == [
        Notice("The API is not answering.", "restart")
    ]
    # Whatever systemd says about the unit: a crash loop sits in "activating" between tries.
    crashing = UnitState("activating", "exit-code", None, at(-5))
    assert notices(api_misses=2, api=crashing)[0] == Notice("The API is not answering.", "rollback")


def test_pending_and_stale_sync_notices():
    assert notices(git=git(1)) == [Notice("1 change is ready to install", "update")]
    assert notices(git=git(2)) == [Notice("2 changes are ready to install", "update")]
    assert notices(last_pull=at(-23 * 60)) == [
        Notice("Data sync has not pulled successfully for 23 minutes", None)
    ]
    assert notices(last_pull=at(-14 * 60)) == []


def test_changed_path_helpers():
    paths = (
        ("M", "deploy/esi-api.service"),
        ("A", "deploy/new.service"),
        ("M", "deploy/Caddyfile"),
        ("M", "deploy/48-wcapi-admin.rules"),
        ("M", "deploy/README.md"),
        ("M", "deploy/rehearsal/x.service"),
        ("M", "src/wcapi/api/main.py"),
    )
    assert service_file_changes(paths) == ["esi-api.service", "new.service"]
    assert manual_steps(paths) == [
        "deploy/new.service",
        "deploy/Caddyfile",
        "deploy/48-wcapi-admin.rules",
    ]
    assert not tool_changed(paths)
    assert tool_changed((("M", "uv.lock"),)) and tool_changed((("M", "src/wcapi/admin/app.py"),))
