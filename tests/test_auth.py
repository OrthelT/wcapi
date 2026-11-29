import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from conftest import ALICE, ALICE_TOKEN, API_TOKENS, sha256_hex
from wcapi.api.main import create_app
from wcapi.config import ApiUser, Settings

FRESHNESS = "/api/freshness"
STATS = "/api/market/stats"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_api_tokens_load_from_environment(monkeypatch: pytest.MonkeyPatch):
    digest = sha256_hex("from-env")
    monkeypatch.setenv(
        "WCAPI_API_TOKENS",
        f'{{"{digest}":{{"username":"carol-frontend","features":["MARKETS"]}}}}',
    )
    assert Settings().api_tokens == {
        digest: ApiUser(username="carol-frontend", features=frozenset({"MARKETS"}))
    }


def test_configured_token_gets_its_features(replica_url: str):
    tokens = {
        sha256_hex("carol-secret"): ApiUser(username="carol", features=frozenset({"MARKETS"}))
    }
    with TestClient(create_app(Settings(database_url=replica_url, api_tokens=tokens))) as c:
        assert c.get(STATS, headers=bearer("carol-secret")).status_code == 200
        assert c.get("/api/doctrines", headers=bearer("carol-secret")).status_code == 403


def test_unknown_token_is_rejected(replica_client: TestClient):
    r = replica_client.get(FRESHNESS, headers=bearer("token-alice"))
    assert r.status_code == 401
    assert r.headers["WWW-Authenticate"] == "Bearer"


def test_digest_is_not_accepted_as_a_token(replica_client: TestClient):
    assert replica_client.get(FRESHNESS, headers=ALICE).status_code == 200
    r = replica_client.get(FRESHNESS, headers=bearer(sha256_hex(ALICE_TOKEN)))
    assert r.status_code == 401


def test_no_configured_tokens_rejects_every_token(replica_url: str):
    with TestClient(create_app(Settings(database_url=replica_url, api_tokens={}))) as c:
        assert c.get(FRESHNESS, headers=ALICE).status_code == 401
        assert c.get(FRESHNESS, headers=bearer("token-alice")).status_code == 401


def test_apps_keep_separate_tokens(replica_url: str):
    other = {sha256_hex("other-secret"): ApiUser(username="other")}
    with (
        TestClient(create_app(Settings(database_url=replica_url, api_tokens=API_TOKENS))) as a,
        TestClient(create_app(Settings(database_url=replica_url, api_tokens=other))) as b,
    ):
        assert a.get(FRESHNESS, headers=ALICE).status_code == 200
        assert b.get(FRESHNESS, headers=ALICE).status_code == 401
        assert b.get(FRESHNESS, headers=bearer("other-secret")).status_code == 200


@pytest.mark.parametrize("key", ["token-alice", "ABCDEF" + "0" * 58, "0" * 63])
def test_api_tokens_key_must_be_a_sha256_hex_digest(key: str):
    with pytest.raises(ValidationError, match="SHA-256") as excinfo:
        Settings(api_tokens={key: ApiUser(username="x")})
    # The rejected key may be a real token pasted in by mistake: keep it out of logs.
    assert key not in str(excinfo.value)


def test_startup_warns_when_no_tokens_are_configured(
    replica_url: str, caplog: pytest.LogCaptureFixture
):
    with TestClient(create_app(Settings(database_url=replica_url, api_tokens={}))):
        pass
    assert "WCAPI_API_TOKENS" in caplog.text
    caplog.clear()
    with TestClient(create_app(Settings(database_url=replica_url, api_tokens=API_TOKENS))):
        pass
    assert "WCAPI_API_TOKENS" not in caplog.text
