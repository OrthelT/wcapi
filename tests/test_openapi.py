from wcapi.api.main import app
from wcapi.api.openapi import SPEC_PATH, render


def test_committed_openapi_matches_app():
    assert SPEC_PATH.exists(), "run: uv run python -m wcapi.api.openapi"
    assert SPEC_PATH.read_text() == render(), (
        "openapi.json is stale; regenerate with: uv run python -m wcapi.api.openapi"
    )


def test_markets_declares_bearer_security():
    spec = app.openapi()
    op = spec["paths"]["/api/markets/regions"]["get"]
    assert op["security"] == [{"HTTPBearer": []}]
