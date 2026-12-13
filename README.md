# wcapi

wcapi serves Winter Coalition market prices, orders and doctrine readiness through a
read-only REST API and an MCP server. **Access is by invitation during alpha.**
Endpoints and response formats may change.

## For testers

Ask the maintainer who invited you for a bearer token and the features you need.
You can use the hosted service without installing wcapi or accessing the database.

### Check your access

In Bash, paste your token at the hidden prompt. The freshness endpoint works with
any valid token. Expect HTTP 200 and a JSON object with refresh times in `tables`.

```bash
read -rsp "API token: " WCAPI_TOKEN
echo
BASE=https://api.wintercomarkets.space
AUTH="Authorization: Bearer $WCAPI_TOKEN"
curl -i -H "$AUTH" "$BASE/api/freshness"
```

Try a request for a feature you have, or explore the [interactive docs](https://api.wintercomarkets.space/docs).

```bash
curl -H "$AUTH" "$BASE/api/market/stats?category_id=6"  # MARKETS
curl -H "$AUTH" "$BASE/api/doctrines"                   # DOCTRINES
unset AUTH WCAPI_TOKEN
```

- **401** means the token is missing or invalid. Check the bearer header and ask for a replacement if needed.
- **403** means your token lacks the required feature. Ask the maintainer to change your access.

To report a problem, include the route or MCP tool, expected and actual behavior,
time with time zone, and HTTP status if available. Keep tokens, private data and
unredacted logs out of issues and screenshots. Report exposed tokens privately
so a maintainer can replace them.

## Endpoints

All are `GET` and need a bearer token. [openapi.json](openapi.json) has the full response shapes.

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

Response bodies include `updated_at`: when the upstream job last refreshed the source table. Market
tables refresh hourly; history refreshes daily.

Responses carry `ETag` and `Cache-Control`; send `If-None-Match` to get a 304.

### Doctrine readiness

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

Use this Claude Code example in a private configuration file. Replace the placeholder
locally and keep the file out of version control. For a local server, use
`http://127.0.0.1:8000/mcp`.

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

## For co-maintainers

Install [uv](https://docs.astral.sh/uv/) and run `uv sync --locked` from the repository root.
Tests and the admin demo (`uv run wcapi-admin --demo`) work without production access.

### Development checks

Run the CI checks before pushing. The unit check requires `systemd-analyze`.

```bash
uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest
deploy/verify-units.sh
```

Tests use a local fixture database and need no production credentials. `tests/conftest.py` builds a small database from
`tests/fixtures/replica_schema.sql` (the upstream table definitions) and `replica_seed.sql`.
Re-copy the schema file when the upstream schema changes for a table the API reads.

`openapi.json` is committed, and a test fails if it differs from the app. After changing routes
or response models, regenerate it:

```bash
uv run python -m wcapi.api.openapi
```

### Run locally

For live data, get a Turso Cloud URL and read-only database token from a maintainer.
The sync process is the only writer to the local replica. Wait for its first successful
pull (about 214 MB) before starting the API. Both processes use `multiprocess_wal`
so reads can continue during subsequent pulls.

```bash
cp .env.example .env  # on first setup only
# Set WCAPI_TURSO_URL and WCAPI_TURSO_AUTH_TOKEN in .env
uv run wcapi-token --env-file .env add dev MARKETS DOCTRINES
uv run wcapi-sync
```

Save the local API token when it appears. In a second terminal, run
`uv run uvicorn wcapi.api.main:app --reload` and open [local docs](http://127.0.0.1:8000/docs).
Use `--env-file .env` for local token changes and restart the API afterward.

### Settings

Environment variables with the `WCAPI_` prefix, or a `.env` file. See `src/wcapi/config.py`.

| Variable | Default | Purpose |
|---|---|---|
| `WCAPI_API_TOKENS` | `{}` | Token digests and access managed by `wcapi-token` |
| `WCAPI_REPLICA_PATH` | `wcmktnewkeep.db` | Local replica file |
| `WCAPI_DATABASE_URL` | the replica at `WCAPI_REPLICA_PATH` | Database the API reads; set only to override |
| `WCAPI_TURSO_URL` | none (required by sync) | Turso Cloud database URL |
| `WCAPI_TURSO_AUTH_TOKEN` | none (required by sync) | Turso Cloud token |
| `WCAPI_SYNC_INTERVAL_MINUTES` | `5` | Wait after each pull finishes |
| `WCAPI_CORS_ALLOW_ORIGINS` | `["*"]` | JSON list of browser origins allowed to call the API |

### API tokens

Only authorized server administrators can issue hosted tokens. See the
[deployment guide](deploy/README.md) for setup, updates, recovery and
[token management](deploy/README.md#api-tokens).
