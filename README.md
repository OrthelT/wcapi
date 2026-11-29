# wcapi

Serves Winter Coalition market and doctrine data through our own OpenAPI 3 REST API. Frontend
apps call this API and never touch the database.

The data comes from `wcmktnewkeep.db`, which [mkts_backend](https://github.com/OrthelT/mkts_backend)
builds and writes to Turso Cloud. wcapi keeps a local replica of it and serves reads from that
copy. Two processes share the replica:

- **Sync** (`wcapi-sync`): pulls changes from Turso Cloud into the replica every few minutes. It
  is the only writer. The first run downloads the whole database (about 214 MB).
- **API** (`wcapi.api.main:app`): reads the replica only. It refuses to start if the replica file
  doesn't exist yet, so start the sync process first.

Both open the replica with Turso's `multiprocess_wal` feature, so the API reads while a pull runs.

## Run locally

Requires [uv](https://docs.astral.sh/uv/) and a Turso Cloud URL and token for the database
(a read-only token is enough).

```bash
uv sync
cp .env.example .env        # set WCAPI_TURSO_URL, WCAPI_TURSO_AUTH_TOKEN and WCAPI_API_TOKENS
uv run wcapi-sync           # downloads wcmktnewkeep.db, then pulls every 5 minutes
uv run uvicorn wcapi.api.main:app --reload   # in another terminal
```

Interactive docs: http://127.0.0.1:8000/docs. Every route needs a bearer token from
`WCAPI_API_TOKENS` (see [API tokens](#api-tokens)).

```bash
AUTH="Authorization: Bearer <your token>"
curl -H "$AUTH" http://127.0.0.1:8000/api/freshness
curl -H "$AUTH" "http://127.0.0.1:8000/api/market/stats?category_id=6"
curl -H "$AUTH" http://127.0.0.1:8000/api/doctrines
```

## API tokens

`WCAPI_API_TOKENS` is a JSON object that maps the SHA-256 hex digest of each token to its user:

```
WCAPI_API_TOKENS={"<digest>":{"username":"alice-frontend","features":["MARKETS","DOCTRINES"]}}
```

The setting holds digests, not tokens, so a leaked settings file exposes no usable token. The
API rejects a key that is not a 64-character lowercase hex digest. With the setting empty or
unset, every request gets 401.

To issue a token:

```bash
uv run python -c 'import secrets, hashlib; t = secrets.token_urlsafe(32); print("token: ", t); print("digest:", hashlib.sha256(t.encode()).hexdigest())'
```

Give the token to the caller and add the digest to `WCAPI_API_TOKENS` with a `username` and the
`features` the caller needs (`MARKETS`, `DOCTRINES`, or none for `/api/freshness` only). To
revoke a token, delete its entry. Restart the API after either change.

## Endpoints

All are `GET` and need a bearer token. `openapi.json` has the full response shapes.

| Path | Feature | Returns |
|---|---|---|
| `/api/freshness` | any | When upstream last refreshed each table the API serves |
| `/api/market/stats` | `MARKETS` | Market stats per type. Filters: `category_id`, `group_id`, `type_id` |
| `/api/market/stats/{type_id}` | `MARKETS` | One type's stats with Jita sell and buy prices |
| `/api/market/orders/{type_id}?side=sell\|buy` | `MARKETS` | Open orders, best price first |
| `/api/market/history/{type_id}?days=30` | `MARKETS` | Daily history (1–730 days) ending at the latest loaded day |
| `/api/market/watchlist` | `MARKETS` | Types the market tracks |
| `/api/doctrines` | `DOCTRINES` | Doctrines with each fit's target, stock and readiness |
| `/api/doctrines/{doctrine_id}` | `DOCTRINES` | One doctrine, including each fit's items |
| `/api/fits/{fit_id}` | `DOCTRINES` | One fit, its items and the doctrines that use it |

Repeat a stats filter to match any of its values (`?category_id=6&category_id=7`); different
filters must all match.

Response bodies include `updated_at`: when mkts_backend last refreshed the source table. Market
tables refresh hourly; history refreshes daily.

Responses carry `ETag` and `Cache-Control`; send `If-None-Match` to get a 304.

### Doctrine readiness

These rules match the wcmkts_new app:

- `fits_on_mkt`: complete fits the market stock supports. The scarcest item decides, rounded down
  to whole fits.
- `target`: from the `ship_targets` table. A fit without a target has `target: null` and
  `readiness_pct: null`; the API never invents a default.
- `readiness_pct`: `fits_on_mkt` as a percent of `target`, capped at 100.

## Settings

Environment variables with the `WCAPI_` prefix, or a `.env` file. See `src/wcapi/config.py`.

| Variable | Default | Purpose |
|---|---|---|
| `WCAPI_REPLICA_PATH` | `wcmktnewkeep.db` | Local replica file |
| `WCAPI_DATABASE_URL` | the replica at `WCAPI_REPLICA_PATH` | Database the API reads; set only to override |
| `WCAPI_TURSO_URL` | none (required by sync) | Turso Cloud database URL |
| `WCAPI_TURSO_AUTH_TOKEN` | none (required by sync) | Turso Cloud token |
| `WCAPI_SYNC_INTERVAL_MINUTES` | `5` | Wait after each pull finishes |
| `WCAPI_CORS_ALLOW_ORIGINS` | `["*"]` | JSON list of browser origins allowed to call the API |

## Development checks

CI runs these; run them before pushing:

```bash
uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest
```

Tests don't need the replica or network access: `tests/conftest.py` builds a small database from
`tests/fixtures/replica_schema.sql` (the upstream table definitions) and `replica_seed.sql`.
Re-copy the schema file when mkts_backend changes a table the API reads.

`openapi.json` is committed, and a test fails if it differs from the app. After changing routes
or response models, regenerate it:

```bash
uv run python -m wcapi.api.openapi
```

The ESI-ingest prototype that preceded this design is at the git tag `prototype-esi`.

## Deployment

See `deploy/README.md`.
