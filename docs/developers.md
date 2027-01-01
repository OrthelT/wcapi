# Developer Guide

This guide covers local development, testing, configuration, and internals for contributors working on wcapi.

- For using the hosted API, see [README.md](../README.md).
- For connecting MCP clients, see [docs/mcp.md](mcp.md).
- For deploying and managing the production VPS, see [docs/deployment.md](deployment.md).

## Architecture

```
mkts_backend (separate repo) -> Turso Cloud -> wcapi-sync -> local replicas <- API + MCP (uvicorn)
```

- **`wcapi-sync`** (`src/wcapi/sync/main.py`) is the sole writer of the local replicas, one database file per market plus the SDE database. It pulls each database's changes from Turso Cloud in turn and checkpoints the WAL after each pull.
- **API and MCP server** (`src/wcapi/api/main.py` and `src/wcapi/mcp/server.py`) run together in one FastAPI app, with the MCP server mounted at `/mcp`. Both `wcapi-sync` and API workers open the replicas with Turso's `multiprocess_wal` feature so reads continue during pulls.
- **EVE SSO sign-in** (`src/wcapi/sso/`) turns wcapi into a stateless OAuth authorization server backed by EVE SSO and ESI alliance checks.

### Markets

[settings.toml](../settings.toml) lists the markets. Each `[markets.<key>]` table is one market with its own Turso Cloud database and replica, and `<key>` is the `market` value callers pass.

- The `primary` market is required. It uses `WCAPI_TURSO_URL`, `WCAPI_TURSO_AUTH_TOKEN` and `WCAPI_REPLICA_PATH`.
- Every other market uses `TURSO_<DATABASE_ALIAS>_URL` and `TURSO_<DATABASE_ALIAS>_TOKEN`, from its `database_alias` in upper case. Its replica is `database_file`, in the same directory as the primary market's replica.
- A market without those two settings is not synced. Until its first download ends, requests for it get 503; the other markets are not affected.

To add a market, add its table to `settings.toml` (copy it from mkts_backend), add its two settings to `wcapi-sync.env`, and add it to the tables in `README.md` and `docs/mcp.md`.

### SDE Database

`is_buildable` in the MCP tool `price_items` comes from the `sdetypes` table of the SDE database (`sdelite2`), which is not part of any market's database. `wcapi-sync` keeps its replica, `sdelite2.db`, in the same directory as the market replicas. One replica serves every market.

It uses `WCAPI_SDE_TURSO_URL` and `WCAPI_SDE_TURSO_AUTH_TOKEN` and is optional: without them, or until the first download ends, `is_buildable` is `null` and everything else works. `price_items` reads it with one query per call.

## Setup

Install [uv](https://docs.astral.sh/uv/) and sync the project environment from the repository root:

```bash
uv sync --locked
```

Running the test suite and the admin TUI demo requires no production credentials or Turso access.

## Development Checks

Run the full CI check suite before pushing. The systemd unit check requires `systemd-analyze`.

```bash
uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest
deploy/verify-units.sh
```

Run a single test file or test case with:

```bash
uv run pytest tests/test_mcp.py
uv run pytest tests/test_mcp.py::test_mcp_feature_gating
```

### Fixture Database

Tests use a local fixture database and need no external credentials. `tests/conftest.py` builds a small replica from `tests/fixtures/replica_schema.sql` (copied from upstream DDL) and `tests/fixtures/replica_seed.sql`. `tests/fixtures/sde_schema.sql` is the same for the SDE database. Re-copy the schema file whenever an upstream table the API reads changes schema.

### OpenAPI Specification

[openapi.json](../openapi.json) is committed to the repository, and a test fails if it drifts from the application. It is always generated with EVE SSO sign-in disabled. After changing routes or response schemas, regenerate it:

```bash
uv run python -m wcapi.api.openapi
```

## Running Locally

### With Live Turso Data

To run against live market and doctrine data, get a Turso Cloud URL and a read-only Turso auth token from a maintainer. Wait for the first `wcapi-sync` pull (about 214 MB) to finish before starting the API.

```bash
cp .env.example .env  # on first setup only
# Set WCAPI_TURSO_URL and WCAPI_TURSO_AUTH_TOKEN in .env, and the TURSO_WCMKTNORTH_* pair to
# serve the deployment market too (about 105 MB more). Set the WCAPI_SDE_TURSO_* pair for
# is_buildable (about 57 MB more)
uv run wcapi-token --env-file .env add dev MARKETS DOCTRINES
uv run wcapi-sync
```

Save the local API token printed by `wcapi-token`. Always pass `--env-file .env` locally—without it, `wcapi-token` targets `/etc/wcapi/esi-api.env`. Restart the API after any local API token change.

In a second terminal, start the API with auto-reload:

```bash
uv run uvicorn wcapi.api.main:app --reload
```

Then open the local interactive docs at `http://127.0.0.1:8000/docs`.

### Testing EVE SSO Sign-In Locally

1. Register a development application at [developers.eveonline.com](https://developers.eveonline.com/) with:
   - **Callback URL:** `http://localhost:8000/callback`
   - **Scope:** `publicData` only
2. Generate a signing key:
   ```bash
   python3 -c "import secrets; print(secrets.token_urlsafe(48))"
   ```
3. Add the four EVE SSO variables to `.env`:
   ```env
   WCAPI_EVE_CLIENT_ID=<client ID>
   WCAPI_EVE_CLIENT_SECRET=<client secret>
   WCAPI_PUBLIC_URL=http://localhost:8000
   WCAPI_SSO_SIGNING_KEY=<signing key>
   ```
4. Restart the API and test sign-in from the terminal or browser:
   ```bash
   uv run wcapi-login --api-url http://localhost:8000
   ```
   Or open `http://localhost:8000/docs`. Use `localhost` rather than `127.0.0.1` so the browser origin matches `WCAPI_PUBLIC_URL`.

### Testing the Admin Tool Locally

You can run the `wcapi-admin` Textual TUI against simulated server data without SSH or systemd:

```bash
uv run wcapi-admin --demo
uv run wcapi-admin --scenario update-fails
```

Available scenarios are defined in `SCENARIOS` inside `src/wcapi/admin/sim.py`.

### Rehearsing Server Setup Locally

To rehearse `deploy/wcapi-setup.sh`, systemd units, polkit rules, and `wcapi-admin` in a disposable rootless Podman container, see [deploy/rehearsal/README.md](../deploy/rehearsal/README.md).

## How EVE SSO Sign-In Works

wcapi acts as an OAuth authorization server (`src/wcapi/sso/`) that authenticates users through EVE SSO:

1. `/authorize` sends the user to EVE SSO (or first to `/consent` for non-localhost clients, naming the receiving site).
2. `/callback` exchanges EVE's authorization code, validates the EVE access token, extracts the character ID, queries ESI for the character's alliance, and checks it against [authorized-users.json](../authorized-users.json).
3. wcapi issues its own signed **access token** (1 hour lifetime) and **refresh token** (30 day lifetime).
4. Each refresh token exchange queries ESI again, so a character that leaves an authorized alliance loses access within about an hour. During an ESI outage, renewals reuse the last ESI alliance confirmation for up to `WCAPI_ESI_GRACE_HOURS` hours.

No OAuth session state is stored in memory or on disk, because production runs multiple uvicorn workers. Client IDs, OAuth state, authorization codes, access tokens, and refresh tokens are signed JWTs derived per purpose from `WCAPI_SSO_SIGNING_KEY` (`src/wcapi/sso/signing.py`). Individual sessions cannot be revoked independently; rotating `WCAPI_SSO_SIGNING_KEY` signs everyone out.

## Settings Reference

Settings are read from environment variables with the `WCAPI_` prefix or from a `.env` file (see `src/wcapi/config.py`).

| Variable | Default | Purpose |
|---|---|---|
| `WCAPI_API_TOKENS` | `{}` | JSON map of SHA-256 token digests to user/feature records, managed by `wcapi-token` |
| `WCAPI_MARKETS_FILE` | `settings.toml` | File listing the markets served ([Markets](#markets)) |
| `WCAPI_REPLICA_PATH` | `wcmktnewkeep.db` | Replica file of the primary market; the other replicas go in the same directory |
| `WCAPI_DATABASE_URL` | Replica at `WCAPI_REPLICA_PATH` | SQLAlchemy URL the API reads for the primary market; set only to override |
| `WCAPI_TURSO_URL` | none (required by sync) | Turso Cloud database URL of the primary market |
| `WCAPI_TURSO_AUTH_TOKEN` | none (required by sync) | Turso Cloud read-only auth token of the primary market |
| `TURSO_WCMKTNORTH_URL` | none | Turso Cloud database URL of the deployment market |
| `TURSO_WCMKTNORTH_TOKEN` | none | Turso Cloud read-only auth token of the deployment market |
| `WCAPI_SDE_TURSO_URL` | none | Turso Cloud database URL of the SDE database ([SDE Database](#sde-database)) |
| `WCAPI_SDE_TURSO_AUTH_TOKEN` | none | Turso Cloud read-only auth token of the SDE database |
| `WCAPI_SYNC_INTERVAL_MINUTES` | `5` | Minutes to wait after each pull finishes before the next pull |
| `WCAPI_CORS_ALLOW_ORIGINS` | `["*"]` | JSON list of browser origins allowed to call the API |
| `WCAPI_EVE_CLIENT_ID` | none | EVE developer application client ID |
| `WCAPI_EVE_CLIENT_SECRET` | none | EVE developer application client secret |
| `WCAPI_PUBLIC_URL` | none | Public base URL of the API (no trailing path). The EVE callback is `<WCAPI_PUBLIC_URL>/callback` |
| `WCAPI_SSO_SIGNING_KEY` | none | At least 32 random characters. Signs OAuth values; changing it signs everyone out |
| `WCAPI_AUTHORIZED_ALLIANCES_FILE` | `authorized-users.json` | JSON file listing alliances whose characters may sign in |
| `WCAPI_SSO_REDIRECT_ALLOWLIST` | Claude, ChatGPT, and Antigravity callbacks | JSON list of non-localhost OAuth redirect URIs allowed to receive a sign-in |
| `WCAPI_ESI_GRACE_HOURS` | `24` | Hours a refresh token exchange may reuse the last ESI alliance confirmation during an ESI outage (`0` disables grace reuse) |

EVE SSO sign-in is enabled when `WCAPI_EVE_CLIENT_ID`, `WCAPI_EVE_CLIENT_SECRET`, `WCAPI_PUBLIC_URL`, and `WCAPI_SSO_SIGNING_KEY` are all set. Setting only a subset causes the API to fail at startup with a message naming the missing variables.
