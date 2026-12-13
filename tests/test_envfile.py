import os
from pathlib import Path

import pytest

from wcapi import envfile

TEXT = '# comment kept\nWCAPI_A=1\n#WCAPI_B=5\nWCAPI_C=["*"]\n'


@pytest.fixture
def env(tmp_path: Path) -> Path:
    path = tmp_path / "x.env"
    path.write_text(TEXT)
    path.chmod(0o660)
    return path


def test_set_value_replaces_one_line_and_keeps_the_rest(env: Path):
    lines = envfile.set_value(envfile.read_lines(env), "WCAPI_A", "2")
    assert lines == ["# comment kept", "WCAPI_A=2", "#WCAPI_B=5", 'WCAPI_C=["*"]']


def test_set_value_appends_when_key_is_only_a_comment(env: Path):
    lines = envfile.set_value(envfile.read_lines(env), "WCAPI_B", "9")
    assert lines[2] == "#WCAPI_B=5" and lines[-1] == "WCAPI_B=9"
    assert envfile.get_value(lines, "WCAPI_B") == "9"


def test_set_value_collapses_a_duplicated_key():
    assert envfile.set_value(["K=1", "X=0", "K=2"], "K", "3") == ["K=3", "X=0"]


def test_get_value_strips_quotes_and_ignores_comments():
    assert envfile.get_value(["K='v'"], "K") == "v"
    assert envfile.get_value(['K="v"'], "K") == "v"
    assert envfile.get_value(["#K=v"], "K") is None


def test_write_lines_keeps_mode_and_adds_one_trailing_newline(env: Path):
    env.write_text("WCAPI_A=1")  # no trailing newline
    envfile.write_lines(env, envfile.set_value(envfile.read_lines(env), "WCAPI_A", "2"))
    assert env.read_text() == "WCAPI_A=2\n"
    assert env.stat().st_mode & 0o777 == 0o660
    assert [p.name for p in env.parent.iterdir()] == ["x.env"]  # no temporary file left


def test_write_lines_does_not_chown_when_not_root(env: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("os.chown", lambda *a: pytest.fail("chown called"))
    monkeypatch.setattr("os.geteuid", lambda: 1000)
    envfile.write_lines(env, ["K=1"])


def test_backup_is_created_once_refreshed_and_restored(env: Path):
    envfile.ensure_backup(env)
    env.write_text("WCAPI_A=2\n")
    envfile.ensure_backup(env)  # must not overwrite
    assert envfile.backup_path(env).read_text() == TEXT
    assert envfile.backup_path(env).stat().st_mode & 0o777 == 0o660
    envfile.restore_backup(env)
    assert env.read_text() == TEXT
    env.write_text("WCAPI_A=3\n")
    envfile.refresh_backup(env)
    assert envfile.backup_path(env).read_text() == "WCAPI_A=3\n"


@pytest.mark.parametrize("value", ["a\nB=1", "a\rB=1"])
def test_set_value_rejects_line_breaks(value: str):
    with pytest.raises(ValueError, match="line break"):
        envfile.set_value(["A=1"], "A", value)


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write a read-only file")
def test_backup_copies_replace_files_this_account_cannot_write(env: Path):
    # Another member's file: this account may replace it in the shared folder but not open it
    # for writing, nor chmod it. A read-only file stands in for that here.
    backup = envfile.backup_path(env)
    backup.write_text("old backup\n")
    backup.chmod(0o440)
    envfile.refresh_backup(env)
    assert backup.read_text() == TEXT and backup.stat().st_mode & 0o777 == 0o660
    env.write_text("WCAPI_A=2\n")
    env.chmod(0o440)
    envfile.restore_backup(env)
    assert env.read_text() == TEXT and env.stat().st_mode & 0o777 == 0o660
    assert sorted(p.name for p in env.parent.iterdir()) == ["x.env", "x.env.bak"]
