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
        "WCAPI_ADMIN_HOST": "admin@example.test",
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
        "admin@example.test",
        "env",
        "TERM=xterm-256color",
        "/usr/local/bin/wcapi-admin",
    ]


@pytest.mark.parametrize("host", ["", "-invalid"])
def test_launcher_requires_destination(fake_ssh: dict[str, str], host: str):
    done = launch({**fake_ssh, "WCAPI_ADMIN_HOST": host})
    assert done.returncode == 1 and "WCAPI_ADMIN_HOST" in done.stderr
    assert not Path(fake_ssh["SSH_LOG"]).exists()


def test_setup_requires_an_explicit_account_without_sudo_user():
    done = with_setup("unset SUDO_USER; check_user")
    assert done.returncode == 1 and "--user NAME" in done.stderr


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
        'plain_file "$file" || fail',  # rule and named units checked before anything changes
        'cp -p -- "$UNITS/$name" "$BACKUP/$name"',
        "git config --system --add safe.directory",
        "ln -sfn",
        'move_settings "$ETC" root:wcapi-admin 660',
        'install -m 644 -o root -g root "$file"',
        '"$APP/deploy/48-wcapi-admin.rules" "$RULE"',
        "systemctl daemon-reload",
    ]
    positions = [body.index(step) for step in order]
    assert positions == sorted(positions)
    between = body[positions[-2] : positions[-1]].splitlines()[1:]
    assert [line.strip() for line in between] == [""]  # nothing can fail in between


FAKE_CHOWN = """#!/bin/sh
printf '%s\\n' "$*" >> "$CHOWN_LOG"
if [ -n "$PLANT_AT" ] && [ ! -e "$PLANT_AT" ] && [ ! -L "$PLANT_AT" ]; then
    if [ "$PLANT_TO" = dir ]; then mkdir "$PLANT_AT"; else ln -s "$PLANT_TO" "$PLANT_AT"; fi
fi
"""


def settings_tree(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    """A scratch $ETC and $OLD_ETC, with a fake chown that can plant an entry mid-run."""
    etc, old_etc, bin_dir = tmp_path / "wcapi", tmp_path / "etc", tmp_path / "bin"
    for folder in (etc, old_etc, bin_dir):
        folder.mkdir()
    (bin_dir / "chown").write_text(FAKE_CHOWN)
    (bin_dir / "chown").chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "CHOWN_LOG": str(tmp_path / "chown.log"),
        "PLANT_AT": "",
        "PLANT_TO": "",
    }
    return etc, old_etc, env


def secret_target(tmp_path: Path) -> Path:
    target = tmp_path / "shadow"
    target.write_text("secret")
    target.chmod(0o600)
    return target


def paths(etc: Path, old_etc: Path) -> str:
    return f'ETC="{etc}"; OLD_ETC="{old_etc}"; trap on_exit EXIT'


def test_setup_refuses_a_symlinked_settings_file_and_puts_both_back(tmp_path: Path):
    etc, old_etc, env = settings_tree(tmp_path)
    target = secret_target(tmp_path)
    (etc / "esi-api.env").symlink_to(target)
    (etc / "wcapi-sync.env").write_text("T=1")
    for args in ['"$ETC" root:wcapi-admin 660', '"$OLD_ETC" root:root 600']:
        done = with_setup(f"{paths(etc, old_etc)}; move_settings {args}", env)
        assert done.returncode == 1 and "is not a plain file" in done.stderr
        assert (etc / "esi-api.env").is_symlink()  # both back where they were
        assert (etc / "wcapi-sync.env").read_text() == "T=1"
        assert sorted(p.name for p in old_etc.iterdir()) == []
    assert not Path(env["CHOWN_LOG"]).exists()  # refused before any chown
    assert target.stat().st_mode & 0o777 == 0o600 and target.read_text() == "secret"


def test_setup_rerun_never_follows_a_link_swapped_in_during_the_fixup(tmp_path: Path):
    etc, old_etc, env = settings_tree(tmp_path)
    target = secret_target(tmp_path)
    for name in ("esi-api.env", "wcapi-sync.env"):
        (etc / name).write_text(f"{name}=1")  # owned by the member after a save in the tool
        (etc / name).chmod(0o640)
    env = {**env, "PLANT_AT": str(etc / "esi-api.env"), "PLANT_TO": str(target)}
    done = with_setup(f'{paths(etc, old_etc)}; move_settings "$ETC" root:wcapi-admin 660', env)
    assert done.returncode == 0, done.stderr
    assert target.stat().st_mode & 0o777 == 0o600 and target.read_text() == "secret"
    for name in ("esi-api.env", "wcapi-sync.env"):
        assert not (etc / name).is_symlink() and (etc / name).read_text() == f"{name}=1"
        assert (etc / name).stat().st_mode & 0o777 == 0o660
    assert str(etc) not in Path(env["CHOWN_LOG"]).read_text()  # only staged copies in $OLD_ETC


def test_setup_fresh_move_replaces_a_planted_link_and_refuses_a_planted_folder(tmp_path: Path):
    etc, old_etc, env = settings_tree(tmp_path)
    trap_dir = tmp_path / "member-dir"
    trap_dir.mkdir()
    for name in ("esi-api.env", "wcapi-sync.env"):
        (old_etc / name).write_text(f"{name}=1")
    (etc / "esi-api.env.bak").write_text("revoked token")
    link = {**env, "PLANT_AT": str(etc / "esi-api.env"), "PLANT_TO": str(trap_dir)}
    done = with_setup(f'{paths(etc, old_etc)}; move_settings "$ETC" root:wcapi-admin 660', link)
    assert done.returncode == 0, done.stderr
    assert list(trap_dir.iterdir()) == []
    assert (etc / "esi-api.env").read_text() == "esi-api.env=1"
    assert not (etc / "esi-api.env").is_symlink()
    assert not (etc / "esi-api.env.bak").exists()

    for name in ("esi-api.env", "wcapi-sync.env"):
        (etc / name).rename(old_etc / name)
    folder = {**env, "PLANT_AT": str(etc / "esi-api.env"), "PLANT_TO": "dir"}
    done = with_setup(f'{paths(etc, old_etc)}; move_settings "$ETC" root:wcapi-admin 660', folder)
    assert done.returncode != 0
    assert list((etc / "esi-api.env").iterdir()) == []  # nothing moved into the folder
    assert (old_etc / "esi-api.env").read_text() == "esi-api.env=1"  # put back by the trap


def test_setup_recovers_a_staged_file_left_by_a_cut_off_run(tmp_path: Path):
    etc, old_etc, env = settings_tree(tmp_path)
    (old_etc / ".esi-api.env.wcapi-setup").write_text("A=1")
    (etc / "wcapi-sync.env").write_text("T=1")
    done = with_setup(f"{paths(etc, old_etc)}; recover_staged", env)
    assert done.returncode == 0, done.stderr
    assert (old_etc / "esi-api.env").read_text() == "A=1"
    (old_etc / ".wcapi-sync.env.wcapi-setup").write_text("T=0")
    done = with_setup(f"{paths(etc, old_etc)}; recover_staged", env)
    assert done.returncode == 1 and "ask for help" in done.stderr


def test_setup_runs_when_bash_finds_it_on_path(tmp_path: Path):
    env = {**os.environ, "PATH": f"{DEPLOY}:{os.environ['PATH']}"}
    done = subprocess.run(
        ["bash", SETUP.name], cwd=tmp_path, env=env, capture_output=True, text=True
    )
    if os.geteuid() == 0:
        pytest.skip("running as root")
    assert done.returncode == 1 and "Run this with sudo." in done.stderr


def test_launcher_says_when_ssh_is_missing(tmp_path: Path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    sh = shutil.which("sh")
    assert sh is not None
    (bin_dir / "sh").symlink_to(sh)
    done = subprocess.run(
        ["sh", str(LAUNCHER)], env={"PATH": str(bin_dir)}, capture_output=True, text=True
    )
    assert done.returncode == 1
    assert done.stderr.strip() == "ssh is not installed on this computer."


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


def test_setup_undo_reloads_right_after_the_settings_move_and_checks_rule_units():
    text = SETUP.read_text()
    assert 'move_settings "$OLD_ETC" root:root 600\n    systemctl daemon-reload\n' in text
    assert '"${SERVICES[@]/#/$APP/deploy/}" "${ONE_SHOTS[@]/#/$APP/deploy/}"' in text


def test_setup_puts_back_a_staged_dangling_link(tmp_path: Path):
    etc, old_etc, env = settings_tree(tmp_path)
    staged = old_etc / ".esi-api.env.wcapi-setup"
    staged.symlink_to(tmp_path / "gone")
    done = with_setup(f"{paths(etc, old_etc)}; recover_staged", env)
    assert done.returncode == 0, done.stderr
    assert (old_etc / "esi-api.env").is_symlink() and not staged.is_symlink()

    (old_etc / "esi-api.env").rename(staged)
    snippet = f'{paths(etc, old_etc)}; ORIGIN[esi-api.env]="$ETC/esi-api.env"; unstage'
    done = with_setup(snippet, env)
    assert done.returncode == 0, done.stderr
    assert (etc / "esi-api.env").is_symlink() and not staged.is_symlink()


def undo_with_saved_unit(tmp_path: Path, unit_text: str) -> subprocess.CompletedProcess[str]:
    backup, rule = tmp_path / "backup", tmp_path / "48-wcapi-admin.rules"
    backup.mkdir(parents=True)
    (backup / "esi-api.service").write_text(unit_text)
    rule.write_text("rule")
    # Stands in for the first step that touches the server, to show the check let undo through.
    stop = "check_no_job_running() { exit 7; }"
    return with_setup(f'BACKUP="{backup}"; RULE="{rule}"; {stop}; undo_mode')


def test_undo_refuses_on_a_server_deployed_fresh(tmp_path: Path):
    fresh = "[Service]\nEnvironmentFile=/etc/wcapi/esi-api.env\n"
    done = undo_with_saved_unit(tmp_path, fresh)
    assert done.returncode == 1
    assert "from the start" in done.stderr and "undo changed nothing" in done.stderr
    assert (tmp_path / "48-wcapi-admin.rules").exists()

    migrated = "[Service]\nEnvironmentFile=/etc/esi-api.env\n"
    assert undo_with_saved_unit(tmp_path / "old", migrated).returncode == 7
