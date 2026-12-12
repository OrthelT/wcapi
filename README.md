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
cp .env.example .env        # set WCAPI_TURSO_URL and WCAPI_TURSO_AUTH_TOKEN
uv run wcapi-token --env-file .env add dev MARKETS DOCTRINES   # prints your token
uv run wcapi-sync           # downloads wcmktnewkeep.db, then pulls every 5 minutes
uv run uvicorn wcapi.api.main:app --reload   # in another terminal
```

Interactive docs: http://127.0.0.1:8000/docs. Every route needs a bearer token (see
[API tokens](#api-tokens)).

```bash
AUTH="Authorization: Bearer <your token>"
curl -H "$AUTH" http://127.0.0.1:8000/api/freshness
curl -H "$AUTH" "http://127.0.0.1:8000/api/market/stats?category_id=6"
curl -H "$AUTH" http://127.0.0.1:8000/api/doctrines
```

## API tokens

Every API route needs a bearer token. Use the `wcapi-token` command to issue, revoke and list
tokens. It edits the `WCAPI_API_TOKENS` line of the API's settings file, and you restart the
API afterwards.

### Issue a token for someone (production)

Run these on the **API server**, not your workstation. The production settings file
`/etc/esi-api.env` is on the server and only root can read it, so every command needs `sudo`.

```bash
ssh orthel@2.28.108.214
sudo /opt/esi-api/app/.venv/bin/wcapi-token add alice-frontend MARKETS DOCTRINES
sudo systemctl restart esi-api
```

`add` takes a username that names the person or app, then the features the token may use:

| Feature | Routes it unlocks |
|---|---|
| `MARKETS` | `/api/market/*` |
| `DOCTRINES` | `/api/doctrines*`, `/api/fits/*` |
| none | `/api/freshness` only (every token can call it) |

The command prints the token once:

```
Added 'alice-frontend' with features: DOCTRINES MARKETS
Token: 3q2-Xv...
Send the token to the user now. It is not stored and can't be shown again.
Now restart the API: sudo systemctl restart esi-api
```

Copy the token and send it to the person privately. The server keeps only its SHA-256 digest,
so if the token is lost, revoke it and issue a new one. Each username can hold one token.

Check that the new token works, from anywhere:

```bash
curl -H "Authorization: Bearer <token>" https://api.wintercomarkets.space/api/freshness
```

### Other commands (production)

```bash
sudo /opt/esi-api/app/.venv/bin/wcapi-token list                    # who has a token, and their features
sudo /opt/esi-api/app/.venv/bin/wcapi-token revoke alice-frontend   # delete a token
sudo systemctl restart esi-api                                      # after add or revoke
```

To change someone's features, revoke their token and add a new one.

### Local development

On your workstation, point the command at the repo's `.env` with `--env-file`, then restart
uvicorn:

```bash
uv run wcapi-token --env-file .env add dev MARKETS DOCTRINES
```

Without `--env-file` the command edits `/etc/esi-api.env`, which exists only on the server.

### Common errors

| Message | Cause and fix |
|---|---|
| `Can't read /etc/esi-api.env. Run with sudo.` | You left out `sudo`. |
| `/etc/esi-api.env does not exist.` | You ran it on your workstation. SSH to the server, or pass `--env-file .env`. |
| `'alice-frontend' already has a token.` | Revoke the old token first. |
| `The key for '<caller>' ... is not a SHA-256 digest` | The file still has the `<digest>` placeholder from the example. Remove that entry with `sudoedit /etc/esi-api.env`. |
| `curl` returns 401 | The API hasn't been restarted, or the token was mistyped. |
| `curl` returns 403 | The token lacks the feature that route needs. |

### How tokens are stored

`WCAPI_API_TOKENS` is one JSON object on one line that maps the SHA-256 hex digest of each
token to its user:

```
WCAPI_API_TOKENS={"<digest>":{"username":"alice-frontend","features":["DOCTRINES","MARKETS"]}}
```

The file holds digests, not tokens, so a leaked settings file exposes no usable token. The API
refuses to start if a key is not a 64-character lowercase hex digest. With the setting empty
or unset, every request gets 401. `wcapi-token` writes this line for you; you don't need to
edit it by hand.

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

## MCP server

The API also exposes a stateless Streamable HTTP [Model Context Protocol](https://modelcontextprotocol.io/)
endpoint at `/mcp`. It uses the same bearer tokens and feature gates (`MARKETS`, `DOCTRINES`) as
the REST API—no separate token or service is needed.

| Tool | Feature | Purpose |
|---|---|---|
| `get_freshness` | any | Upstream refresh timestamps for each served table |
| `search_market_items` | `MARKETS` | Search market stats by name, category or group (sorted, bounded) |
| `get_market_item` | `MARKETS` | One item's market stats with Jita comparison and markup % |
| `get_order_book` | `MARKETS` | Top open sell and/or buy orders for one item |
| `get_market_history` | `MARKETS` | Daily price and volume history plus summary statistics |
| `get_watchlist` | `MARKETS` | Filtered list of watched market items |
| `get_low_stock_items` | `MARKETS` | Actively traded items with low days of supply remaining |
| `get_market_movers` | `MARKETS` | Unusual price changes or volume surges vs. a baseline window |
| `price_items` | `MARKETS` | Batch-price a list of items locally vs. Jita with stock warnings |
| `list_doctrines` | `DOCTRINES` | Doctrines and fit readiness (optional `only_below_target` filter) |
| `get_doctrine` | `DOCTRINES` | One doctrine by ID or name, including item stock |
| `get_fit` | `DOCTRINES` | One fit by ID or name, its items and the doctrines that use it |
| `get_doctrine_gaps` | `DOCTRINES` | Fits below target ranked by readiness, with bottleneck items and units needed |
| `get_doctrine_item_demand` | `DOCTRINES` | Deduplicated bottleneck item demand aggregated across understocked fits |
| `get_item_doctrine_usage` | `DOCTRINES` | Reverse lookup of every doctrine and fit that uses an item |
| `get_fit_cost` | `DOCTRINES` | Full fitted ship cost (hull + fittings), local vs. Jita |

### Connecting an MCP client

Example `.mcp.json` for Claude Code (replace the URL with `http://127.0.0.1:8000/mcp` for local
development):

```json
{
  "mcpServers": {
    "wcapi": {
      "type": "http",
      "url": "https://api.wintercomarkets.space/mcp",
      "headers": {
        "Authorization": "Bearer <your token>"
      }
    }
  }
}
```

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
