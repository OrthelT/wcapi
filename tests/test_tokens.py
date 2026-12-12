import json
import os
import stat
from pathlib import Path

import pytest

from wcapi import tokens
from wcapi.api.auth import hash_token
from wcapi.config import Settings

ENV = """\
# comment kept
WCAPI_REPLICA_PATH=/opt/esi-api/data/wcmktnewkeep.db
WCAPI_API_TOKENS={}
WCAPI_CORS_ALLOW_ORIGINS=["*"]
"""


@pytest.fixture
def env_file(tmp_path: Path) -> Path:
    path = tmp_path / "esi-api.env"
    path.write_text(ENV)
    path.chmod(0o600)
    return path


def run(env_file: Path, *args: str) -> int:
    return tokens.main(["--env-file", str(env_file), *args])


def token_line(env_file: Path) -> dict:
    for line in env_file.read_text().splitlines():
        if line.startswith("WCAPI_API_TOKENS="):
            return json.loads(line.removeprefix("WCAPI_API_TOKENS="))
    raise AssertionError("no WCAPI_API_TOKENS line")


def printed_token(out: str) -> str:
    line = next(line for line in out.splitlines() if line.startswith("Token: "))
    return line.removeprefix("Token: ")


def test_add_stores_digest_and_prints_token(env_file: Path, capsys: pytest.CaptureFixture[str]):
    assert run(env_file, "add", "carol", "MARKETS", "DOCTRINES") == 0

    token = printed_token(capsys.readouterr().out)
    assert token_line(env_file) == {
        hash_token(token): {"username": "carol", "features": ["DOCTRINES", "MARKETS"]}
    }
    assert token not in env_file.read_text()


def test_add_keeps_other_lines_and_file_mode(env_file: Path):
    run(env_file, "add", "carol", "MARKETS")

    lines = env_file.read_text().splitlines()
    assert lines[0] == "# comment kept"
    assert lines[1] == "WCAPI_REPLICA_PATH=/opt/esi-api/data/wcmktnewkeep.db"
    assert lines[3] == 'WCAPI_CORS_ALLOW_ORIGINS=["*"]'
    assert stat.S_IMODE(os.stat(env_file).st_mode) == 0o600


def test_added_tokens_load_into_settings(env_file: Path, capsys: pytest.CaptureFixture[str]):
    run(env_file, "add", "carol", "MARKETS")
    carol = printed_token(capsys.readouterr().out)
    run(env_file, "add", "dave")
    dave = printed_token(capsys.readouterr().out)

    loaded = Settings(_env_file=env_file).api_tokens  # type: ignore[call-arg]
    assert loaded[hash_token(carol)].features == {"MARKETS"}
    assert loaded[hash_token(dave)].features == frozenset()


def test_add_appends_line_when_missing(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    path = tmp_path / ".env"
    path.write_text("WCAPI_TURSO_URL=libsql://x")

    run(path, "add", "carol", "MARKETS")

    token = printed_token(capsys.readouterr().out)
    assert path.read_text().splitlines()[0] == "WCAPI_TURSO_URL=libsql://x"
    assert hash_token(token) in token_line(path)


def test_add_rejects_duplicate_username(env_file: Path, capsys: pytest.CaptureFixture[str]):
    run(env_file, "add", "carol", "MARKETS")
    before = env_file.read_text()

    assert run(env_file, "add", "carol", "DOCTRINES") == 1
    assert "already has a token" in capsys.readouterr().err
    assert env_file.read_text() == before


def test_add_rejects_unknown_feature(env_file: Path, capsys: pytest.CaptureFixture[str]):
    assert run(env_file, "add", "carol", "markets") == 1
    assert "Unknown feature" in capsys.readouterr().err
    assert env_file.read_text() == ENV


def test_revoke_removes_entry(env_file: Path, capsys: pytest.CaptureFixture[str]):
    run(env_file, "add", "carol", "MARKETS")
    run(env_file, "add", "dave", "MARKETS")

    assert run(env_file, "revoke", "carol") == 0
    assert [u["username"] for u in token_line(env_file).values()] == ["dave"]


def test_revoke_unknown_user_fails(env_file: Path, capsys: pytest.CaptureFixture[str]):
    assert run(env_file, "revoke", "nobody") == 1
    assert "No token for" in capsys.readouterr().err


def test_list_shows_users_not_digests(env_file: Path, capsys: pytest.CaptureFixture[str]):
    run(env_file, "add", "carol", "MARKETS")
    capsys.readouterr()

    assert run(env_file, "list") == 0
    out = capsys.readouterr().out
    assert "carol" in out
    assert "MARKETS" in out
    assert next(iter(token_line(env_file))) not in out


def test_placeholder_key_is_reported(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    path = tmp_path / "esi-api.env"
    path.write_text('WCAPI_API_TOKENS={"<digest>":{"username":"<caller>","features":[]}}\n')

    assert run(path, "list") == 1
    assert "not a SHA-256 digest" in capsys.readouterr().err


def test_missing_file_is_reported(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    assert run(tmp_path / "nope.env", "list") == 1
    assert "does not exist" in capsys.readouterr().err


def test_default_env_file_is_in_the_settings_directory():
    assert tokens.DEFAULT_ENV_FILE == Path("/etc/wcapi/esi-api.env")


def test_set_features_keeps_the_same_token(env_file: Path):
    token = tokens.add(env_file, "carol", ["MARKETS"])
    tokens.set_features(env_file, "carol", ["DOCTRINES"])
    assert token_line(env_file) == {
        hash_token(token): {"username": "carol", "features": ["DOCTRINES"]}
    }


def test_set_features_rejects_unknown_user_and_feature(env_file: Path):
    tokens.add(env_file, "carol", [])
    with pytest.raises(tokens.TokenError, match="No token for 'dave'"):
        tokens.set_features(env_file, "dave", [])
    with pytest.raises(tokens.TokenError, match="Unknown feature KILLS"):
        tokens.set_features(env_file, "carol", ["KILLS"])


def test_replace_issues_a_new_token_with_the_same_access(env_file: Path):
    old = tokens.add(env_file, "carol", ["MARKETS", "DOCTRINES"])
    new = tokens.replace(env_file, "carol")
    assert new != old
    assert token_line(env_file) == {
        hash_token(new): {"username": "carol", "features": ["DOCTRINES", "MARKETS"]}
    }


@pytest.mark.parametrize("name", ["", "has space", "a" * 65, "semi;colon", "ünïcode"])
def test_add_rejects_bad_names_and_writes_nothing(env_file: Path, name: str):
    before = env_file.read_text()
    with pytest.raises(tokens.TokenError, match="1 to 64 letters"):
        tokens.add(env_file, name, [])
    assert env_file.read_text() == before


def test_cli_set_features_and_replace(env_file: Path, capsys: pytest.CaptureFixture[str]):
    run(env_file, "add", "carol", "MARKETS")
    capsys.readouterr()
    assert run(env_file, "set-features", "carol", "DOCTRINES") == 0
    assert run(env_file, "replace", "carol") == 0
    out = capsys.readouterr().out
    assert hash_token(printed_token(out)) in token_line(env_file)
    assert token_line(env_file)[hash_token(printed_token(out))]["features"] == ["DOCTRINES"]


def test_every_feature_has_help_text():
    assert set(tokens.FEATURE_HELP) == set(tokens.FEATURES)
