"""Regenerate the committed spec: `uv run python -m wcapi.api.openapi`."""

import json
from pathlib import Path

from wcapi.api.main import app

SPEC_PATH = Path(__file__).resolve().parents[3] / "openapi.json"


def render() -> str:
    return json.dumps(app.openapi(), indent=2, sort_keys=True) + "\n"


if __name__ == "__main__":
    SPEC_PATH.write_text(render())
    print(f"wrote {SPEC_PATH}")
