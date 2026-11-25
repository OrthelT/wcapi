# wcapi

Caches EVE Online ESI data in a database and serves it through our own OpenAPI 3 REST API.
Frontend apps call this API, never ESI directly.

Two processes share the database models:

- **Worker** (`wcapi-worker`): fetches from ESI on a staggered schedule and writes to the database.
  It is the only writer. It sends conditional requests, honours ESI rate limits, and stops a job
  for a cooldown period after repeated 4xx responses.
- **API** (`wcapi.api.main:app`): reads from the database only. No ESI calls on the request path.

Toy scope: region list and market history for The Forge (Tritanium).

## Run locally

Requires [uv](https://docs.astral.sh/uv/).

```bash
uv sync
cp .env.example .env        # set WCAPI_ESI_CONTACT; the worker won't start without it
uv run wcapi-worker         # creates wcapi.db, then fetches regions and history
uv run uvicorn wcapi.api.main:app --reload
```

Start the worker before the API on a new database; the worker creates the tables.

Interactive docs: http://127.0.0.1:8000/docs. Stub bearer tokens: `token-alice` (has the
`MARKETS` feature) and `token-bob` (none).

```bash
curl -H "Authorization: Bearer token-alice" http://127.0.0.1:8000/api/markets/regions
curl -H "Authorization: Bearer token-alice" \
  "http://127.0.0.1:8000/api/markets/regions/10000002/history?type_id=34"
```

## Endpoints

| Method and path | Returns |
|---|---|
| `GET /api/markets/regions` | Named regions and when they were fetched |
| `GET /api/markets/regions/{region_id}/history?type_id=` | Daily market history for one item type |

Responses carry `ETag` and `Cache-Control`; send `If-None-Match` to get a 304. All `/api/markets`
routes need a bearer token for a user with the `MARKETS` feature.

## Settings

Environment variables with the `WCAPI_` prefix, or a `.env` file. See `src/wcapi/config.py`.

| Variable | Default | Purpose |
|---|---|---|
| `WCAPI_DATABASE_URL` | `sqlite+aioturso:///wcapi.db` | Database (Turso via SQLAlchemy async) |
| `WCAPI_ESI_CONTACT` | none (required by worker) | Contact sent to ESI in the `User-Agent` |
| `WCAPI_CORS_ALLOW_ORIGINS` | `["*"]` | JSON list of browser origins allowed to call the API |
| `WCAPI_ESI_COMPATIBILITY_DATE` | `2026-08-18` | ESI `X-Compatibility-Date` |
| `WCAPI_MARKET_REGION_IDS`, `WCAPI_MARKET_TYPE_IDS` | `[10000002]`, `[34]` | What the history job fetches |

## Development checks

CI runs these; run them before pushing:

```bash
uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest
```

`openapi.json` is committed, and a test fails if it differs from the app. After changing routes
or response models, regenerate it:

```bash
uv run python -m wcapi.api.openapi
```

## Deployment

See `deploy/README.md`.
