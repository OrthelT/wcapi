"""Regenerate the committed spec: `uv run python -m wcapi.api.openapi`.

The committed spec is the one with EVE SSO sign-in off, whatever the local `.env` says: the
sign-in addresses it would otherwise contain depend on the server.
"""

import json
from pathlib import Path

from wcapi.api.main import create_app
from wcapi.config import Settings

SPEC_PATH = Path(__file__).resolve().parents[3] / "openapi.json"


def render() -> str:
    settings = Settings(
        eve_client_id=None, eve_client_secret=None, public_url=None, sso_signing_key=None
    )
    return json.dumps(create_app(settings).openapi(), indent=2, sort_keys=True) + "\n"


if __name__ == "__main__":
    SPEC_PATH.write_text(render())
    print(f"wrote {SPEC_PATH}")
