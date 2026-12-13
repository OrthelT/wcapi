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
    sent = Path(fake_ssh["SSH_LOG"]).read_text().split("\n")
    assert sent[:2] == ["-o", "ServerAliveInterval=15"]
    assert sent[2:7] == [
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
    assert "Putting back the previous version. This can take a few minutes." in done.stdout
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


def test_launcher_says_when_the_tool_is_missing_on_the_server(fake_ssh: dict[str, str]):
    done = launch({**fake_ssh, "SSH_EXIT": "127"})
    assert done.returncode == 1
    assert "The admin tool is not set up on the server yet" in done.stdout + done.stderr


def with_setup(snippet: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """Runs a bash snippet with the setup script's functions defined (sourcing skips main)."""
    return subprocess.run(
        ["bash", "-c", f'source "$1"; {snippet}', "bash", str(SETUP)],
        env=env,
        capture_output=True,
        text=True,
    )


def test_setup_keeps_its_backup_out_of_the_group_writable_folder():
    text = SETUP.read_text()
    assert "BACKUP=/var/lib/wcapi-setup\n" in text
    assert 'install -d -o root -g root -m 700 "$BACKUP"' in text


def test_setup_saves_units_first_and_reloads_right_after_the_settings_move():
    body = SETUP.read_text().split("install_mode() {")[1].split("\n}\n")[0]
    order = [
        'cp -p -- "$UNITS/$name" "$BACKUP/$name"',
        "git config --system --add safe.directory",
        "ln -sfn",
        "check_settings_files",
        'place_settings_file "$name"',
        'install -m 644 -o root -g root "$file"',
        '"$APP/deploy/48-wcapi-admin.rules" "$RULE"',
        "systemctl daemon-reload",
    ]
    positions = [body.index(step) for step in order]
    assert positions == sorted(positions)
    between = body[positions[-2] : positions[-1]].splitlines()[1:]
    assert [line.strip() for line in between] == [""]  # nothing can fail in between


def test_setup_refuses_a_symlinked_settings_file(tmp_path: Path):
    etc, old_etc = tmp_path / "wcapi", tmp_path / "etc"
    etc.mkdir()
    old_etc.mkdir()
    target = tmp_path / "shadow"
    target.write_text("secret")
    target.chmod(0o600)
    (etc / "esi-api.env").symlink_to(target)
    (etc / "wcapi-sync.env").write_text("T=1")
    paths = f'ETC="{etc}"; OLD_ETC="{old_etc}"'
    install = with_setup(f"{paths}; check_settings_files")
    assert install.returncode == 1 and "is not a plain file" in install.stderr
    install = with_setup(f"{paths}; place_settings_file esi-api.env")
    assert install.returncode == 1 and "is not a plain file" in install.stderr
    undo = with_setup(f"{paths}; restore_settings_file esi-api.env")
    assert undo.returncode == 1 and "is not a plain file" in undo.stderr
    assert (old_etc / "esi-api.env").is_symlink()  # moved, then left alone
    assert target.stat().st_mode & 0o777 == 0o600 and target.read_text() == "secret"


FAKE_SYSTEMCTL = """#!/bin/sh
[ "$1" = is-active ] || exit 0
n=$(cat "$POLLS" 2>/dev/null || echo 0)
echo $((n + 1)) > "$POLLS"
[ "$n" -lt "$UP_FOR" ]
"""


@pytest.mark.parametrize(("up_for", "healthy"), [(1000, True), (3, False)])
def test_setup_health_wait_needs_the_services_to_stay_up(
    tmp_path: Path, up_for: int, healthy: bool
):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, text in [
        ("systemctl", FAKE_SYSTEMCTL),
        ("sleep", "#!/bin/sh\n"),
        ("journalctl", "#!/bin/sh\necho journal\n"),
    ]:
        (bin_dir / name).write_text(text)
        (bin_dir / name).chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "POLLS": str(tmp_path / "polls"),
        "UP_FOR": str(up_for),
    }
    done = with_setup("restart_services", env)
    assert (done.returncode == 0) is healthy
    if not healthy:
        assert "did not keep running" in done.stdout


def test_setup_says_how_to_continue_after_ctrl_c():
    done = with_setup('trap on_exit EXIT; STEP="moving the settings files"; exit 130')
    assert done.returncode == 130
    assert "stopped before it finished; run it again" in done.stderr
    assert "read the error above" not in done.stderr
