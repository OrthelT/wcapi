import asyncio
import json
import os
import re
import socket
import sys
import threading
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from wcapi.admin.backend import NotPermitted, ServerError
from wcapi.admin.real import (
    JOB_TIMEOUT,
    Completed,
    RealServer,
    parse_commits,
    parse_journal,
    parse_name_status,
    parse_unit,
    run_command,
)


def test_parse_unit():
    text = (
        "ActiveState=active\nResult=success\nActiveEnterTimestamp=@1796518790\n"
        "InactiveEnterTimestamp=\n"
    )
    state = parse_unit(text)
    assert state.active_state == "active" and state.result == "success"
    assert state.active_since == datetime.fromtimestamp(1796518790, UTC)
    assert state.finished_at is None


def test_parse_unit_failed_oneshot_has_no_active_enter_timestamp():
    text = (
        "ActiveState=failed\nResult=exit-code\nActiveEnterTimestamp=\n"
        "InactiveEnterTimestamp=@1796518800\n"
    )
    state = parse_unit(text)
    assert state.active_state == "failed" and state.result == "exit-code"
    assert state.active_since is None
    assert state.finished_at == datetime.fromtimestamp(1796518800, UTC)


def test_parse_unit_missing_result_is_success():
    assert parse_unit("ActiveState=inactive\n").result == "success"


def test_parse_journal_handles_binary_messages_and_junk():
    lines = [
        json.dumps(
            {
                "__REALTIME_TIMESTAMP": "1796518790000000",
                "MESSAGE": "pull ok",
                "_SYSTEMD_UNIT": "wcapi-sync.service",
                "PRIORITY": "6",
                "__CURSOR": "c1",
            }
        ),
        "not json",
        json.dumps(
            {
                "__REALTIME_TIMESTAMP": "1796518791000000",
                "MESSAGE": [104, 105, 255],
                "UNIT": "wcapi-update.service",
                "_SYSTEMD_UNIT": "init.scope",
                "__CURSOR": "c2",
            }
        ),
    ]
    first, second = parse_journal("\n".join(lines))
    assert (first.unit, first.message, first.priority, first.cursor) == (
        "wcapi-sync.service",
        "pull ok",
        6,
        "c1",
    )
    assert second.unit == "wcapi-update.service" and second.message == "hi�"
    assert second.priority == 6


def test_parse_commits_and_name_status():
    sha = "a" * 40
    assert parse_commits(f"{sha}\x00feat: x\x00with nul\n")[0].subject == "feat: x\x00with nul"
    assert parse_commits("") == ()
    assert parse_name_status("M\tdeploy/a.service\nA\tsrc/x.py\nR100\told\tnew\n") == (
        ("M", "deploy/a.service"),
        ("A", "src/x.py"),
        ("R", "new"),
    )


class FakeRun:
    def __init__(self, replies: dict[str, Completed]):
        self.replies, self.calls = replies, []
        self.time_limits: list[float | None] = []

    async def __call__(self, argv: Sequence[str], *, time_limit: float | None = None) -> Completed:
        self.calls.append(list(argv))
        self.time_limits.append(time_limit)
        for needle, reply in self.replies.items():
            if needle in " ".join(argv):
                return reply
        return Completed(0, "", "")


def make(tmp_path: Path, replies: dict[str, Completed] | None = None) -> tuple[RealServer, FakeRun]:
    run = FakeRun(replies or {})
    return RealServer(app_dir=tmp_path, env_dir=tmp_path, run=run), run


async def test_restart_command_and_refusal(tmp_path: Path):
    server, run = make(tmp_path)
    await server.restart(["wcapi-sync.service", "esi-api.service"])
    assert run.calls == [
        ["systemctl", "--no-ask-password", "restart", "wcapi-sync.service", "esi-api.service"]
    ]
    refused, _ = make(
        tmp_path, {"restart": Completed(1, "", "Failed: Interactive authentication required.")}
    )
    with pytest.raises(NotPermitted):
        await refused.restart(["esi-api.service"])
    denied, _ = make(tmp_path, {"restart": Completed(1, "", "Access denied")})
    with pytest.raises(NotPermitted):
        await denied.restart(["esi-api.service"])
    broken, _ = make(tmp_path, {"start": Completed(5, "", "Unit wcapi-update.service not found.")})
    with pytest.raises(ServerError) as info:
        await broken.start("wcapi-update.service")
    assert "not found" in info.value.details


async def test_start_does_not_block_and_never_prompts(tmp_path: Path):
    server, run = make(tmp_path)
    await server.start("wcapi-update.service")
    assert run.calls == [
        ["systemctl", "--no-ask-password", "--no-block", "start", "wcapi-update.service"]
    ]


async def test_the_github_check_waits_for_its_job(tmp_path: Path):
    server, run = make(tmp_path)
    assert await server.start_and_wait("wcapi-fetch.service") is True
    assert run.calls == [["systemctl", "--no-ask-password", "start", "wcapi-fetch.service"]]
    assert run.time_limits == [JOB_TIMEOUT]
    unit = (Path(__file__).parent.parent / "deploy/wcapi-fetch.service").read_text()
    assert JOB_TIMEOUT > int(re.findall(r"^TimeoutStartSec=(\d+)$", unit, re.M)[0])

    failed_job = (
        "Job for wcapi-fetch.service failed because the control process exited with error code."
    )
    failed, _ = make(tmp_path, {"start": Completed(1, "", failed_job)})
    assert await failed.start_and_wait("wcapi-fetch.service") is False
    refused, _ = make(tmp_path, {"start": Completed(1, "", "Access denied")})
    with pytest.raises(NotPermitted):
        await refused.start_and_wait("wcapi-fetch.service")
    missing, _ = make(tmp_path, {"start": Completed(5, "", "Unit wcapi-fetch.service not found.")})
    with pytest.raises(ServerError):
        await missing.start_and_wait("wcapi-fetch.service")


async def test_unit_command_and_failure(tmp_path: Path):
    server, run = make(tmp_path, {"systemctl show": Completed(0, "ActiveState=active\n", "")})
    assert (await server.unit("esi-api.service")).active_state == "active"
    assert run.calls == [
        [
            "systemctl",
            "show",
            "esi-api.service",
            "--timestamp=unix",
            "-p",
            "ActiveState,Result,ActiveEnterTimestamp,InactiveEnterTimestamp",
        ]
    ]
    bad, _ = make(tmp_path, {"systemctl show": Completed(1, "", "boom")})
    with pytest.raises(ServerError) as info:
        await bad.unit("esi-api.service")
    assert info.value.details == "boom"


async def test_journal_arguments(tmp_path: Path):
    server, run = make(tmp_path)
    await server.journal(
        ["a.service", "b.service"], since=datetime.fromtimestamp(100, UTC), after="cur", limit=50
    )
    assert run.calls[0] == [
        "journalctl", "--no-pager", "--all", "-o", "json", "-n", "50", "-u", "a.service",
        "-u", "b.service", "--since", "@100", "--after-cursor", "cur",
    ]  # fmt: skip


def entry(seconds: int, message: str, cursor: str, priority: int = 6) -> str:
    return json.dumps(
        {
            "__REALTIME_TIMESTAMP": f"{seconds}000000",
            "MESSAGE": message,
            "PRIORITY": str(priority),
            "__CURSOR": cursor,
        }
    )


async def test_journal_errors_only_filters_at_the_source(tmp_path: Path):
    by_priority = "\n".join([entry(1, "segfault", "c1", 3), entry(4, "ERROR: both", "c4", 3)])
    # --grep with -n may list newest first.
    by_text = "\n".join([entry(4, "ERROR: both", "c4", 3), entry(2, "ERROR: text", "c2")])
    server, run = make(
        tmp_path,
        {"-p 0..3": Completed(0, by_priority, ""), "--grep": Completed(0, by_text, "")},
    )
    lines = await server.journal(
        ["a.service"], since=datetime.fromtimestamp(100, UTC), limit=2, errors_only=True
    )
    base = [
        "journalctl", "--no-pager", "--all", "-o", "json", "-n", "2", "-u", "a.service",
        "--since", "@100",
    ]  # fmt: skip
    assert run.calls == [
        [*base, "-p", "0..3"],
        [
            *base, "--case-sensitive=yes", "--grep",
            r"\b(ERROR|CRITICAL)\b|Traceback \(most recent call last\)",
        ],
    ]  # fmt: skip
    assert [line.cursor for line in lines] == ["c2", "c4"]  # merged, in time order, newest 2


async def test_journal_errors_only_with_no_text_match(tmp_path: Path):
    by_priority = entry(1, "segfault", "c1", 3)
    server, _ = make(
        tmp_path, {"-p 0..3": Completed(0, by_priority, ""), "--grep": Completed(1, "", "")}
    )
    assert [line.cursor for line in await server.journal([], errors_only=True)] == ["c1"]
    broken, _ = make(tmp_path, {"--grep": Completed(1, "", "Failed to open journal")})
    with pytest.raises(ServerError):
        await broken.journal([], errors_only=True)


async def test_journal_is_oldest_first_and_failure_raises(tmp_path: Path):
    out = "\n".join(
        json.dumps({"__REALTIME_TIMESTAMP": f"{n}000000", "MESSAGE": f"m{n}"}) for n in (1, 2)
    )
    server, _ = make(tmp_path, {"journalctl": Completed(0, out, "")})
    assert [line.message for line in await server.journal([])] == ["m1", "m2"]
    bad, _ = make(tmp_path, {"journalctl": Completed(1, "", "no")})
    with pytest.raises(ServerError):
        await bad.journal([])


async def test_last_line(tmp_path: Path):
    line = json.dumps({"__REALTIME_TIMESTAMP": "5000000", "MESSAGE": "pull ok"})
    server, run = make(tmp_path, {"journalctl": Completed(0, line, "")})
    found = await server.last_line("wcapi-sync.service", "pull ok (1)")
    assert found and found.message == "pull ok"
    assert run.calls[0] == [
        "journalctl", "--no-pager", "--all", "-o", "json", "-n", "1", "-u", "wcapi-sync.service",
        "--grep", r"pull\ ok\ \(1\)",
    ]  # fmt: skip
    nomatch, _ = make(tmp_path, {"journalctl": Completed(1, "", "")})
    assert await nomatch.last_line("x.service", "y") is None
    broken, _ = make(tmp_path, {"journalctl": Completed(1, "", "Failed to open journal")})
    with pytest.raises(ServerError) as info:
        await broken.last_line("x.service", "y")
    assert info.value.details == "Failed to open journal"
    junk, _ = make(tmp_path, {"journalctl": Completed(0, "garbage", "")})
    assert await junk.last_line("x.service", "y") is None


async def test_git_state(tmp_path: Path):
    head, remote = "a" * 40, "b" * 40
    server, run = make(
        tmp_path,
        {
            "log -1 --format=%H%x00%s HEAD": Completed(0, f"{head}\x00old\n", ""),
            "log -1 --format=%H%x00%s origin/main": Completed(0, f"{remote}\x00new\n", ""),
            "log --reverse": Completed(0, f"{remote}\x00new\n", ""),
            "diff --name-status": Completed(0, "M\tdeploy/esi-api.service\n", ""),
            "diff --quiet": Completed(1, "", ""),
            "refs/wcapi/previous": Completed(1, "", ""),
        },
    )
    git = await server.git()
    assert git.head.subject == "old" and git.remote and git.remote.sha == remote
    assert [c.subject for c in git.pending] == ["new"]
    assert git.changed_paths == (("M", "deploy/esi-api.service"),)
    assert git.dirty and not git.has_previous and git.fetched_at is None
    assert all(call[:3] == ["git", "-C", str(tmp_path)] for call in run.calls)


async def test_git_without_remote_and_with_previous(tmp_path: Path):
    head, prev = "a" * 40, "c" * 40
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "FETCH_HEAD").write_text("")
    server, _ = make(
        tmp_path,
        {
            "log -1 --format=%H%x00%s HEAD": Completed(0, f"{head}\x00old\n", ""),
            "origin/main": Completed(128, "", "unknown revision"),
            "diff --quiet": Completed(0, "", ""),
            "refs/wcapi/previous": Completed(0, f"{prev}\n", ""),
        },
    )
    git = await server.git()
    assert git.remote is None and git.pending == () and git.changed_paths == ()
    assert not git.dirty and git.has_previous and git.fetched_at is not None
    same, _ = make(
        tmp_path,
        {
            "log -1 --format=%H%x00%s HEAD": Completed(0, f"{head}\x00old\n", ""),
            "refs/wcapi/previous": Completed(0, f"{head}\n", ""),
        },
    )
    assert not (await same.git()).has_previous


async def test_git_failures_raise(tmp_path: Path):
    bad_head, _ = make(tmp_path, {"HEAD": Completed(128, "", "not a repo")})
    with pytest.raises(ServerError) as info:
        await bad_head.git()
    assert info.value.details == "not a repo"
    head = "a" * 40
    odd_diff, _ = make(
        tmp_path,
        {
            "log -1 --format=%H%x00%s HEAD": Completed(0, f"{head}\x00old\n", ""),
            "diff --quiet": Completed(129, "", "usage"),
        },
    )
    with pytest.raises(ServerError):
        await odd_diff.git()


async def test_api_status_none_when_nothing_listens(tmp_path: Path):
    server = RealServer(
        app_dir=tmp_path,
        env_dir=tmp_path,
        run=FakeRun({}),
        api_url="http://127.0.0.1:9/api/freshness",
    )
    assert await server.api_status() is None


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
async def test_preflight_reports_unwritable_settings(tmp_path: Path):
    locked = tmp_path / "etc"
    locked.mkdir(mode=0o500)
    pre = await RealServer(app_dir=tmp_path, env_dir=locked, run=FakeRun({})).preflight()
    assert pre.settings_writable is False and pre.journal_readable and pre.git_readable


async def test_preflight_journal_permission_text(tmp_path: Path):
    server, _ = make(tmp_path, {"journalctl": Completed(0, "", "insufficient permissions")})
    assert not (await server.preflight()).journal_readable


async def test_run_command_captures_output_and_replaces_bad_bytes():
    code = "import sys; sys.stdout.buffer.write(b'a\\xffb'); sys.stderr.write('e'); sys.exit(3)"
    done = await run_command([sys.executable, "-c", code])
    assert done == Completed(3, "a�b", "e")


async def test_run_command_missing_executable():
    with pytest.raises(ServerError):
        await run_command(["/nonexistent/wcapi-test-binary"])


async def test_run_command_timeout_kills_the_process(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("wcapi.admin.real.COMMAND_TIMEOUT", 0.2)
    with pytest.raises(ServerError) as info:
        await run_command([sys.executable, "-c", "import time; time.sleep(30)"])
    assert str(info.value) == "The server did not answer in time."
    assert "time.sleep" in info.value.details


def test_parse_journal_priority_is_defensive():
    def priority(value: object) -> int:
        entry = {"__REALTIME_TIMESTAMP": "1000000", "PRIORITY": value}
        return parse_journal(json.dumps(entry))[0].priority

    assert priority("3") == 3 and priority(4) == 4
    assert priority(float("inf")) == 6 and priority("x") == 6 and priority(None) == 6


async def test_run_command_rejects_nul_byte():
    with pytest.raises(ServerError):
        await run_command(["echo", "a\x00b"])


async def test_run_command_cancellation_kills_the_child(tmp_path: Path):
    pid_file = tmp_path / "pid"
    code = f"import os, time; open({str(pid_file)!r}, 'w').write(str(os.getpid())); time.sleep(30)"
    task = asyncio.create_task(run_command([sys.executable, "-c", code]))
    for _ in range(100):
        if pid_file.exists() and pid_file.read_text():
            break
        await asyncio.sleep(0.05)
    pid = int(pid_file.read_text())
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


async def test_api_status_none_for_a_non_http_listener(tmp_path: Path):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)

    def garbage() -> None:
        conn, _ = listener.accept()
        conn.recv(4096)
        conn.sendall(b"not http at all\r\n\r\n")
        conn.close()

    thread = threading.Thread(target=garbage, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{listener.getsockname()[1]}/api/freshness"
    server = RealServer(app_dir=tmp_path, env_dir=tmp_path, run=FakeRun({}), api_url=url)
    assert await server.api_status() is None
    thread.join(5)
    listener.close()


async def test_api_status_ignores_proxy_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)

    def reply() -> None:
        conn, _ = listener.accept()
        conn.recv(4096)
        conn.sendall(b"HTTP/1.0 204 No Content\r\n\r\n")
        conn.close()

    thread = threading.Thread(target=reply, daemon=True)
    thread.start()
    for name in ("http_proxy", "HTTP_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    url = f"http://127.0.0.1:{listener.getsockname()[1]}/api/freshness"
    server = RealServer(app_dir=tmp_path, env_dir=tmp_path, run=FakeRun({}), api_url=url)
    started = time.monotonic()
    assert await server.api_status() == 204
    assert time.monotonic() - started < 3
    thread.join(5)
    listener.close()


async def test_git_remote_dropped_when_pending_lookup_fails(tmp_path: Path):
    head, remote = "a" * 40, "b" * 40
    for failing in ("log --reverse", "diff --name-status"):
        server, _ = make(
            tmp_path,
            {
                "log -1 --format=%H%x00%s HEAD": Completed(0, f"{head}\x00old\n", ""),
                "log -1 --format=%H%x00%s origin/main": Completed(0, f"{remote}\x00new\n", ""),
                "log --reverse": Completed(0, f"{remote}\x00new\n", ""),
                "diff --name-status": Completed(0, "M\tx\n", ""),
                failing: Completed(128, "", "bad"),
            },
        )
        git = await server.git()
        assert git.remote is None and git.pending == () and git.changed_paths == ()
