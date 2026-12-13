import os
import shutil
import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).parent.parent / "deploy"
LAUNCHER = DEPLOY / "wcapi-admin-launcher.sh"
SETUP = DEPLOY / "wcapi-setup.sh"

FAKE_SSH = """#!/bin/sh
printf '%s\\n' "$@" > "$SSH_LOG"
[ -n "$SSH_OUT" ] && printf '%s\\n' "$SSH_OUT"
exit "${SSH_EXIT:-0}"
"""


@pytest.fixture
def fake_ssh(tmp_path: Path) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "ssh").write_text(FAKE_SSH)
    (bin_dir / "ssh").chmod(0o755)
    return {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "SSH_LOG": str(tmp_path / "ssh.log"),
        "SSH_OUT": "",
        "SSH_EXIT": "0",
    }


def launch(env: dict[str, str], *args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["sh", str(LAUNCHER), *args], env=env, input=stdin, capture_output=True, text=True
    )


def test_scripts_parse():
    assert subprocess.run(["bash", "-n", str(SETUP)]).returncode == 0
    assert subprocess.run(["sh", "-n", str(LAUNCHER)]).returncode == 0
    assert os.access(SETUP, os.X_OK) and os.access(LAUNCHER, os.X_OK)


@pytest.mark.skipif(shutil.which("dash") is None, reason="needs dash")
def test_launcher_is_posix_sh():
    assert subprocess.run(["dash", "-n", str(LAUNCHER)]).returncode == 0


def test_launcher_opens_the_tool_with_a_known_terminal_type(fake_ssh: dict[str, str]):
    done = launch(fake_ssh)
    assert done.returncode == 0
    assert Path(fake_ssh["SSH_LOG"]).read_text().split("\n")[:5] == [
        "-t",
        "orthel@2.28.108.214",
        "env",
        "TERM=xterm-256color",
        "/usr/local/bin/wcapi-admin",
    ]


def test_launcher_host_override_and_connection_failure(fake_ssh: dict[str, str]):
    done = launch({**fake_ssh, "WCAPI_ADMIN_HOST": "me@example.test", "SSH_EXIT": "255"})
    assert done.returncode == 1
    assert "Could not connect to the server." in done.stdout + done.stderr
    assert "me@example.test" in Path(fake_ssh["SSH_LOG"]).read_text()


def test_rescue_asks_first_and_defaults_to_no(fake_ssh: dict[str, str]):
    done = launch(fake_ssh, "--rescue", stdin="\n")
    assert done.returncode == 0 and "Nothing was changed." in done.stdout
    assert not Path(fake_ssh["SSH_LOG"]).exists()


def test_rescue_starts_the_rollback_and_reports(fake_ssh: dict[str, str]):
    done = launch({**fake_ssh, "SSH_OUT": "active\nactive"}, "--rescue", stdin="y\n")
    assert done.returncode == 0
    assert "Done. The API and the data sync are running." in done.stdout
    sent = Path(fake_ssh["SSH_LOG"]).read_text()
    assert "systemctl --no-ask-password start wcapi-rollback.service" in sent
    failed = launch({**fake_ssh, "SSH_OUT": "active\nfailed"}, "--rescue", stdin="y\n")
    assert failed.returncode == 1 and "could not be put back" in failed.stdout


def test_setup_refuses_without_root():
    if os.geteuid() == 0:
        pytest.skip("running as root")
    done = subprocess.run(["bash", str(SETUP)], capture_output=True, text=True)
    assert done.returncode != 0 and "Run this with sudo." in done.stdout + done.stderr


def test_setup_never_uses_destructive_git_or_chmod_777():
    text = SETUP.read_text()
    for banned in ["reset --hard", "git clean", "chmod 777", "chmod -R", "NOPASSWD"]:
        assert banned not in text
