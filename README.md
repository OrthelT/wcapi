# wcapi

wcapi serves Winter Coalition market prices, orders and doctrine readiness through a
read-only REST API and an MCP server. **Access during alpha is for characters in the
coalition's alliances.** Endpoints and response formats may change.

## For testers

Sign in with an EVE character whose alliance has access. The alliances are listed in
[authorized-users.json](authorized-users.json). You can use the hosted service without
installing wcapi or accessing the database.

Signing in asks EVE only who the character is (the `publicData` scope). wcapi keeps no EVE
token. It asks EVE's public API which alliance the character is in, at sign-in and again about
once an hour while you stay signed in.

### Sign in from an MCP client

Add the server without a token. The client opens your browser the first time it connects;
pick a character and approve. The client stores the sign-in and renews it.

```bash
claude mcp add --transport http wcapi https://api.wintercomarkets.space/mcp
```

In Claude Code, run `/mcp`, choose `wcapi` and authenticate. Other MCP clients that support
OAuth work the same way. See [Connecting an MCP client](#connecting-an-mcp-client).

### Sign in for scripts and curl

Download the sign-in command once. It needs Python 3.10 or later and nothing else.

```bash
curl -fsS https://api.wintercomarkets.space/login.py -o wcapi_login.py
python3 wcapi_login.py
```

Your browser opens. Pick a character and approve; the terminal then says who is signed in.
The sign-in is saved in `~/.config/wcapi/token.json`, readable only by you.

`python3 wcapi_login.py token` prints a valid access token and renews it when needed. The
freshness endpoint works for everyone who is signed in. Expect HTTP 200 and a JSON object
with refresh times in `tables`.

```bash
BASE=https://api.wintercomarkets.space
AUTH="Authorization: Bearer $(python3 wcapi_login.py token)"
curl -i -H "$AUTH" "$BASE/api/freshness"
curl -H "$AUTH" "$BASE/api/market/stats?category_id=6"
curl -H "$AUTH" "$BASE/api/doctrines"
```

An access token lasts one hour, so build `AUTH` again in long-running scripts. In Python,
import the same file:

```python
from wcapi_login import access_token

headers = {"Authorization": f"Bearer {access_token()}"}
```

A sign-in lasts 30 days from its last use. `python3 wcapi_login.py logout` deletes it. For a
server other than the hosted one, pass `--api-url` or set `WCAPI_URL`.

Explore the routes in the [interactive docs](https://api.wintercomarkets.space/docs). To call
them from that page, click Authorize, then the EVE login button, and sign in in the window that
opens. This sign-in lasts an hour or until you reload the page; after an hour, log out in the
same place and sign in again. The page does not take maintainer-issued tokens; use those with `curl` or in a script.

### Tokens without an EVE character

A maintainer can issue a bearer token for a service that can't sign in with EVE. Such a token
may be limited to some features. Use it the same way:

```bash
read -rsp "API token: " WCAPI_TOKEN
echo
curl -i -H "Authorization: Bearer $WCAPI_TOKEN" https://api.wintercomarkets.space/api/freshness
unset WCAPI_TOKEN
```

### Errors

- **401** means the token is missing, invalid or expired. Sign in again, or check the bearer
  header.
- **403** means a maintainer-issued token lacks the required feature. Ask the maintainer to
  change its access.
- **"No access for this character"** in the browser means the character's alliance is not on
  the list. Sign in with a character in an alliance that is.

To report a problem, include the route or MCP tool, expected and actual behavior,
time with time zone, and HTTP status if available. Keep tokens, private data and
unredacted logs out of issues and screenshots. Report exposed tokens privately
so a maintainer can replace them.

## Endpoints

All are `GET` and need a bearer token: an access token from EVE sign-in or a maintainer-issued token. [openapi.json](openapi.json) has the full response shapes.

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
endpoint at `/mcp`. It uses the same sign-in, bearer tokens and feature gates (`MARKETS`,
`DOCTRINES`) as the REST API—no separate token or service is needed.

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

With EVE sign-in, the client needs only the address. This is the Claude Code configuration;
`claude mcp add --transport http wcapi https://api.wintercomarkets.space/mcp` writes the same.
For a local server, use `http://localhost:8000/mcp`.

```json
{
  "mcpServers": {
    "wcapi": {
      "type": "http",
      "url": "https://api.wintercomarkets.space/mcp"
    }
  }
}
```

The server follows the MCP authorization specification: a request without a token gets a 401
that names `/.well-known/oauth-protected-resource/mcp`, and the client registers itself at
`/register`. Clients on your own machine receive the sign-in on a `localhost` address. Hosted
clients (claude.ai and ChatGPT connectors, Antigravity) work when their callback address is in
`WCAPI_SSO_REDIRECT_ALLOWLIST`.

To use a maintainer-issued token instead, add it as a header. Keep the file out of version
control.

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

To try EVE sign-in locally, register an application at
[developers.eveonline.com](https://developers.eveonline.com/) with the callback
`http://localhost:8000/callback` and the `publicData` scope. Set the four sign-in variables
below in `.env`, with `WCAPI_PUBLIC_URL=http://localhost:8000`, and restart the API. Then run
`uv run wcapi-login --api-url http://localhost:8000`, or sign in on
[the docs page](http://localhost:8000/docs). Open it at `localhost`, not `127.0.0.1`: its
address must match `WCAPI_PUBLIC_URL`.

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
| `WCAPI_EVE_CLIENT_ID` | none | EVE application client ID |
| `WCAPI_EVE_CLIENT_SECRET` | none | EVE application secret |
| `WCAPI_PUBLIC_URL` | none | Address users reach the API at. The EVE callback is this plus `/callback` |
| `WCAPI_SSO_SIGNING_KEY` | none | At least 32 random characters. Signs the tokens sign-in issues; changing it signs everyone out |
| `WCAPI_AUTHORIZED_ALLIANCES_FILE` | `authorized-users.json` | Alliances whose characters may sign in |
| `WCAPI_SSO_REDIRECT_ALLOWLIST` | Claude, ChatGPT and Antigravity callbacks | JSON list of non-localhost addresses a client may receive a sign-in at |

EVE sign-in is on when the first four sign-in variables are set. Setting only some of them
stops the API at startup with a message naming the missing ones.

### Sign in with EVE

wcapi is an OAuth authorization server that signs users in through EVE
(`src/wcapi/sso/`). `/callback` exchanges EVE's code, validates the EVE token, reads the
character ID, asks ESI for the character's alliance and checks it against
`authorized-users.json`. wcapi then issues its own access token (1 hour) and refresh token
(30 days). Each refresh asks ESI again, so a character that leaves the listed alliances loses
access within about an hour.

Nothing is stored. Client IDs, authorization codes and tokens are signed with
`WCAPI_SSO_SIGNING_KEY`, so any API worker can verify them. One sign-in can't be revoked;
changing the key signs everyone out. To change who has access, edit `authorized-users.json`
and deploy; the API reads it at startup.

See the [deployment guide](deploy/README.md#eve-sso-sign-in) for production setup.

### API tokens

Only authorized server administrators can issue hosted tokens. See the
[deployment guide](deploy/README.md) for setup, updates, recovery and
[token management](deploy/README.md#api-tokens).
