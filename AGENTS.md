# AGENTS.md

This file provides guidance to coding agents when working with code in this repository.

wcapi serves EVE Online market prices, orders and doctrine readiness through a read-only REST
API and an MCP server. `README.md` documents the endpoints, MCP tools, readiness fields and
`WCAPI_*` settings. `deploy/README.md` documents the production server.

## Commands

```bash
uv sync --locked

# CI checks
uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest
deploy/verify-units.sh                    # needs systemd-analyze

uv run pytest tests/test_mcp.py                          # one file
uv run pytest tests/test_mcp.py::test_mcp_feature_gating # one test

uv run python -m wcapi.api.openapi        # regenerate openapi.json after route or schema changes
uv run wcapi-admin --demo                 # admin tool on simulated data
uv run wcapi-admin --scenario update-fails  # scenarios: SCENARIOS in admin/sim.py
```

Tests and the demo need no credentials. To run against live data (needs `WCAPI_TURSO_URL` and a
read-only `WCAPI_TURSO_AUTH_TOKEN` in `.env`):

```bash
uv run wcapi-token --env-file .env add dev MARKETS DOCTRINES  # without --env-file it edits production's file
uv run wcapi-sync                                             # first pull downloads about 214 MB
uv run uvicorn wcapi.api.main:app --reload                    # second terminal, after the first pull
```

## Architecture

```
mkts_backend (separate repo) -> Turso Cloud -> wcapi-sync -> local replica <- API + MCP (uvicorn)
```

### Sync and replica

- `wcapi-sync` (`sync/main.py`) is the only writer of the replica. It checkpoints the WAL after
  each pull because pyturso's sync engine does not.
- The sync process and each API worker open the same file, so every connection needs Turso's
  experimental `multiprocess_wal` feature (`db/session.py`). Turso ignores misspelled feature
  names without an error.
- mkts_backend owns the schema. `db/replica.py` maps only the columns the API reads; never run
  `create_all` against the replica. Its docstrings record upstream data quirks (for example,
  `market_history.type_id` is text). `tests/fixtures/replica_schema.sql` is a copy of the upstream
  DDL; re-copy it when a table the API reads changes upstream.
- Timestamps are stored as naive UTC. Convert with `utc()` / `utc_or_none()` in `api/caching.py`.
- `sqlalchemy` is pinned to 2.0.45: pyturso's async dialect breaks on later versions.

### REST and MCP

Both run in one FastAPI app (`api/main.py`); MCP is mounted at `/mcp`. They share tokens, feature
names and query logic, but authenticate separately:

- REST: router dependencies from `api/auth.py`. Routes return `cached(...) or body` to set the
  `ETag` and answer 304.
- MCP: `mcp/auth.py` wraps the ASGI app and passes the user and database sessionmaker to tools
  through context variables. Register tools with `gated_tool` (`mcp/tools/_common.py`), which
  enforces the feature.
- MCP tools reuse the routers' query helpers and `api/schemas.py`. Doctrine readiness rules live
  in `api/routers/doctrines.py`; change them there so REST and MCP stay the same.

A new MCP tool also needs an entry in the server `instructions` (`mcp/server.py`), the tool table
in `README.md` and the tool name set in `tests/test_mcp.py`. A new feature name needs `FEATURES`
and `FEATURE_HELP` in `tokens.py`. A new served table needs `SERVED_TABLES` (`api/freshness.py`)
and fixture rows.

`doctrine_name()` and `_doctrine_names` work around inconsistent doctrine names upstream. The fix
belongs in mkts_backend, after which they get removed; do not add more name handling here.

### Tokens and settings

`config.py` reads `WCAPI_*` variables. API tokens are stored only as SHA-256 digests in the
`WCAPI_API_TOKENS` JSON line, and the API reads them at startup. `tokens.py` (CLI and admin tool)
and `admin/settings.py` edit settings files through `envfile.py`, which replaces the file
atomically and leaves other lines unchanged.

### Admin tool (`admin/`, Textual)

The owner manages production with it using arrow keys and Enter, so routine server jobs must not
require typing commands.

- All machine access goes through the `Server` protocol (`admin/backend.py`), implemented by
  `real.py` (systemd, journald, git) and `sim.py` (demo and tests). Change both together.
- Keep decision logic in pure modules (`updates.py`, `health.py`) and display in `screens/`.
- Pass untrusted text (logs, commit subjects) through `widgets.printable()` and render it with
  `markup=False`.
- Health checks depend on other code: the API is healthy when `/api/freshness` without a token
  returns 401, the sync process when it logs `pull ok`.

### Deploy

Production is one VPS: Caddy -> `esi-api.service` (the API) plus `wcapi-sync.service`. The admin
tool's Update fast-forwards the server to `origin/main` and installs `deploy/*.service` as root.

- `tests/test_deploy.py` and `tests/test_deploy_scripts.py` constrain the unit files, polkit rule
  and setup script. Unit names must match between `admin/backend.py` and `48-wcapi-admin.rules`.
- Update does not install the Caddyfile, polkit rule or setup script; they need a manual step.
- A new settings key goes in `deploy/*.env.example`, and in `admin/sim.py`'s copy if the admin
  tool reads it.
- `deploy/rehearsal/README.md` rehearses server setup in a local container.

## Tests

`tests/conftest.py` builds a small replica from `tests/fixtures/` and removes `.env` and `WCAPI_*`
values, so tests see only the `Settings` they pass. Admin UI tests drive `AdminApp` with
`SimServer` and Textual's `run_test`; `SimServer` uses a simulated clock.
