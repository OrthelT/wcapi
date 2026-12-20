import json
from pathlib import Path

import pytest

from wcapi.sso.alliances import load_alliances
from wcapi.sso.signing import Signer

KEY = "k" * 32


def test_signed_value_round_trips():
    signer = Signer(KEY)
    token = signer.sign("access", {"sub": "42", "name": "Alice"}, ttl=60, now=1000)
    payload = signer.verify("access", token, now=1030)
    assert payload is not None
    assert payload["sub"] == "42" and payload["name"] == "Alice"
    assert payload["exp"] == 1060


def test_expired_value_is_rejected():
    signer = Signer(KEY)
    token = signer.sign("access", {"sub": "42"}, ttl=60, now=1000)
    assert signer.verify("access", token, now=1060) is None


def test_value_without_ttl_does_not_expire():
    signer = Signer(KEY)
    token = signer.sign("client", {"r": ["http://localhost/cb"]}, ttl=None, now=1000)
    assert signer.verify("client", token, now=10**10) is not None


def test_value_signed_for_one_purpose_fails_for_another():
    """A refresh token must not work as an access token, even though one key signs both."""
    signer = Signer(KEY)
    refresh = signer.sign("refresh", {"sub": "42"}, ttl=60, now=1000)
    assert signer.verify("access", refresh, now=1001) is None


def test_value_signed_with_another_key_is_rejected():
    token = Signer("a" * 32).sign("access", {"sub": "42"}, ttl=60, now=1000)
    assert Signer("b" * 32).verify("access", token, now=1001) is None


@pytest.mark.parametrize("junk", ["", "not-a-token", "a.b.c", "x" * 500])
def test_junk_is_rejected(junk: str):
    assert Signer(KEY).verify("access", junk) is None


def test_unsigned_token_is_rejected():
    """alg=none must never verify."""
    import jwt

    forged = jwt.encode({"sub": "42", "use": "access"}, key="", algorithm="none")
    assert Signer(KEY).verify("access", forged) is None


def test_secret_derivation_is_stable_and_purpose_bound():
    signer = Signer(KEY)
    assert signer.derive("client-secret", "abc") == signer.derive("client-secret", "abc")
    assert signer.derive("client-secret", "abc") != signer.derive("client-secret", "abd")
    assert signer.derive("client-secret", "abc") != signer.derive("other", "abc")
    assert signer.derive("client-secret", "abc") != Signer("z" * 32).derive("client-secret", "abc")


def test_load_alliances_reads_the_repository_format(tmp_path: Path):
    path = tmp_path / "authorized-users.json"
    path.write_text(
        json.dumps(
            {"authorized-alliances": [{"99003581": "Fraternity."}, {"1727758877": "Northern C."}]}
        )
    )
    assert load_alliances(path) == {99003581: "Fraternity.", 1727758877: "Northern C."}


def test_committed_alliance_file_loads():
    alliances = load_alliances(Path(__file__).parents[1] / "authorized-users.json")
    assert alliances[99003581] == "Fraternity."
    assert len(alliances) == 8


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        "{}",
        '{"authorized-alliances": {}}',
        '{"authorized-alliances": [{"abc": "Name"}]}',
        '{"authorized-alliances": ["99003581"]}',
        '{"authorized-alliances": []}',
    ],
)
def test_load_alliances_rejects_a_malformed_file(tmp_path: Path, content: str):
    path = tmp_path / "authorized-users.json"
    path.write_text(content)
    with pytest.raises(ValueError, match="authorized-users.json"):
        load_alliances(path)


def test_load_alliances_reports_a_missing_file(tmp_path: Path):
    with pytest.raises(ValueError, match="does not exist"):
        load_alliances(tmp_path / "missing.json")
