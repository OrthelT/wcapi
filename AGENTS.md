# AGENTS.md

This file provides guidance to coding agents when working with code in this repository.

wcapi serves EVE Online market prices, orders and doctrine readiness through a read-only REST
API and an MCP server. `README.md` documents the endpoints and readiness fields, `docs/mcp.md`
documents MCP client setup and tools, `docs/developers.md` documents local development and
`WCAPI_*` settings, and `docs/deployment.md` documents the production server.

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
uv run wcapi-login --api-url http://localhost:8000  # EVE sign-in against a local API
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
mkts_backend (separate repo) -> Turso Cloud -> wcapi-sync -> local replicas <- API + MCP (uvicorn)
```

### Markets

- `settings.toml` lists the markets; `markets.py` reads it. Each market has its own Turso Cloud
  database and replica with the same tables. `docs/developers.md` "Markets" describes the settings.
- Callers choose one with `market`, default `primary`. REST gets it from the `Session` dependency
  (`api/deps.py`); an MCP tool declares `market: MarketKey = PRIMARY` and calls
  `open_session(market)`. `tests/test_markets.py` fails for a tool that is not in its list.
- The SDE database (`db/sde.py`) is not a market: one replica, `sdelite2.db`, serves all of them and
  holds `sdetypes.is_buildable`. It is optional; `MarketDatabases.sde_session()` returns None until
  its replica is there, and the caller then reports the value as unknown.
- Only the primary market is required. A problem with another market must not stop the API, the sync
  process or the primary market: `MarketDatabases` (`db/markets.py`) answers 503 until the replica's
  `-info` file exists, because the database file exists at full size during the first download.

### Sync and replica

- `wcapi-sync` (`sync/main.py`) is the only writer of the replicas. It checkpoints the WAL after
  each pull because pyturso's sync engine does not.
- The sync process and each API worker open the same files, so every connection needs Turso's
  experimental `multiprocess_wal` feature (`db/session.py`). Turso ignores misspelled feature
  names without an error.
- mkts_backend owns the schema. `db/replica.py` maps only the columns the API reads; never run
  `create_all` against the replica. Its docstrings record upstream data quirks (for example,
  `market_history.type_id` is text). `tests/fixtures/replica_schema.sql` is a copy of the upstream
  DDL (`sde_schema.sql` for the SDE database); re-copy it when a table the API reads changes upstream.
- Timestamps are stored as naive UTC. Convert with `utc()` / `utc_or_none()` in `api/caching.py`.
- `sqlalchemy` is pinned to 2.0.45: pyturso's async dialect breaks on later versions.

### REST and MCP

Both run in one FastAPI app (`api/main.py`); MCP is mounted at `/mcp`. They share tokens, feature
names and query logic, but authenticate separately. Both resolve a bearer token with
`resolve_user` (`api/auth.py`): a manual token first, then an EVE SSO access token.

- REST: router dependencies from `api/auth.py`. Routes return `cached(...) or body` to set the
  `ETag` and answer 304.
- MCP: `mcp/auth.py` wraps the ASGI app and passes the user and market databases to tools
  through context variables. Register tools with `gated_tool` (`mcp/tools/_common.py`), which
  enforces the feature.
- MCP tools reuse the routers' query helpers and `api/schemas.py`. Doctrine readiness rules live
  in `api/routers/doctrines.py`; change them there so REST and MCP stay the same.
- The Hit List (`api/routers/hit_list.py`) follows wcmkts_new's Hit List page:
  `services/hit_list_service.py` and `pages/hit_list.py` there. Its default days of cover and
  stock bands are constants copied from wcmkts_new's `settings.toml`. Change the rules in
  wcmkts_new first, then here, so that the page and the API show the same numbers.

A new MCP tool also needs an entry in the server `instructions` (`mcp/server.py`), the tool table
in `docs/mcp.md`, the tool name set in `tests/test_mcp.py` and `REPLICA_TOOLS` in
`tests/test_markets.py`. A new feature name needs `FEATURES`
and `FEATURE_HELP` in `tokens.py`. A new served table needs `SERVED_TABLES` (`api/freshness.py`)
and fixture rows.

`doctrine_name()` and `_doctrine_names` work around inconsistent doctrine names upstream. The fix
belongs in mkts_backend, after which they get removed; do not add more name handling here.

### EVE SSO sign-in (`sso/`)

wcapi is an OAuth authorization server that signs users in through EVE. It is on only when
`Settings.sso_enabled` is true; with it off, none of its routes exist.

- The MCP SDK supplies `/authorize`, `/token`, `/register` and the metadata routes;
  `sso/provider.py` implements the SDK's provider. `/callback` (`sso/routes.py`) is where EVE
  sends the browser back. These are Starlette routes, so they are not in `openapi.json`.
- Nothing is stored, because the API runs several workers. Client IDs, the state sent through
  EVE, authorization codes and tokens are JWTs signed per purpose (`sso/signing.py`). Do not add
  state that only one worker would have.
- Access is decided in two places: `complete_sign_in` and `exchange_refresh_token` ask ESI for
  the character's alliance; `user_for_token` checks the alliance inside the token on every
  request without a network call.
- `redirect_allowed` decides who can receive a sign-in: loopback or the allowlist. Anyone can
  register a client, so loosening it lets a third-party site collect sign-ins. A client that
  is not on loopback goes through `/consent`, which names the receiving site, before EVE;
  `/callback` then requires the approval cookie that the POST to `/consent` sets.
- `/docs` signs in as a built-in client (`DOCS_CLIENT_ID`), which can receive a sign-in only at
  `/docs/oauth2-redirect` on wcapi itself and skips `/consent`. With sign-in on, `api/docs.py`
  serves `api/docs.html` and declares EVE sign-in in the served OpenAPI spec in place of the
  bearer token; with it off, FastAPI's page with the token box is served. The committed
  `openapi.json` is always the spec with sign-in off.
- `api/docs.html` replaces Swagger UI's sign-in dialog by subclassing its components, so the
  Swagger UI version is fixed there. No test runs that script: try a sign-in in a browser after
  changing the page or the version.
- Sign-in lines in the API log (`wcapi.sso`, level INFO) appear only because `FastMCP()`
  configures root logging at INFO.
- `login.py` (`wcapi-login`) uses only the standard library and imports nothing from wcapi: the
  API serves it at `/login.py` for users who do not install wcapi. A test enforces this.
- Tests use a fake EVE (`tests/sso_util.py`); `create_app(eve_transport=..., clock=...)` exist
  for them. Tests that need real connections use the `live` fixture.

### Tokens and settings

`config.py` reads `WCAPI_*` variables. Manual API tokens are stored only as SHA-256 digests in the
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
  returns 401, the sync process when it logs
  `pull ok market=primary`.
- The API health check sends `HEALTH_CHECK_USER_AGENT` (`api/access_log.py`) so the API leaves
  it out of the uvicorn access log. Only requests from loopback are left out.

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

## Terminology

Use explicit, canonical names consistently across code, documentation, and chat.
Do not rotate synonyms or use shorthand, even when the meaning seems obvious
from context. Prefer repetition over ambiguity.

For example, when working with OAuth:
- `JWT claim` instead of `claim`
- `access token` or `refresh token` instead of `token`
- `authorization code` instead of `code`
