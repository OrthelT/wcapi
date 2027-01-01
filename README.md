# wcapi
wcapi serves Winter Coalition EVE Online market prices, orders, and doctrine readiness through a read-only REST API and an MCP server.

wcapi is in **general beta**. Access is open to EVE Online characters in authorized Winter Coalition alliances ([authorized-users.json](authorized-users.json)) via EVE SSO sign-in. You can use the hosted service at `https://api.wintercomarkets.space` without installing wcapi.

## Getting Started
Start by exploring the available endpoints in the live [interactive API docs](https://api.wintercomarkets.space/docs). Click **Authorize**, sign in with an authorized EVE character, and try any endpoint directly in your browser.

### Using the API
#### Authentication

wcapi authenticates users with EVE SSO. Signing in asks EVE only who your character is (the `publicData` scope) and grants access to members of WinterCo Alliances.

To authenticate from a terminal or script, download the standalone sign-in helper. It's a simple python script that will launch a browser window to sign in and then save a token locally.
Linux/Mac (use WSL on Windows):
```bash
curl -fsS https://api.wintercomarkets.space/login.py -o wcapi_login.py
python3 wcapi_login.py
```

Your browser opens to complete EVE SSO sign-in. Once approved, your sign-in is saved to `~/.config/wcapi/token.json` 

Helper commands:
- `python3 wcapi_login.py token` — prints a valid access token, refreshing it automatically when needed
- `python3 wcapi_login.py status` — shows which character is signed in
- `python3 wcapi_login.py logout` — deletes the saved sign-in

#### Making Authenticated Requests

Send your access token in the `Authorization: Bearer <access token>` header.

**Python** (using `requests` and `wcapi_login.py` in the project directory):

```python
import requests
from wcapi_login import access_token

# get market orders for Tritanium (type_id: 34)
url = "https://api.wintercomarkets.space/api/market/orders/34"
response = requests.get(
    url,
    headers={"Authorization": f"Bearer {access_token()}"},
    timeout=10,
)
response.raise_for_status()
trit_orders = response.json()

print(f"Sell orders: {len(trit_orders['sell'])}, Buy orders: {len(trit_orders['buy'])}")
if trit_orders["sell"]:
    print(f"Lowest sell price: {trit_orders['sell'][0]['price']}")
```

**JavaScript** (Node.js 18+, saved as an `.mjs` file or with `"type": "module"` in `package.json`, using `wcapi_login.py` to obtain and refresh the access token):

```javascript
import { execFileSync } from "node:child_process";

const accessToken = execFileSync("python3", ["wcapi_login.py", "token"], {
  encoding: "utf8",
}).trim();

// get market orders for Tritanium (type_id: 34)
const response = await fetch(
  "https://api.wintercomarkets.space/api/market/orders/34",
  {
    headers: { Authorization: `Bearer ${accessToken}` },
  },
);

if (!response.ok) {
  throw new Error(`Request failed with HTTP ${response.status}`);
}

const tritOrders = await response.json();
console.log(
  `Sell orders: ${tritOrders.sell.length}, Buy orders: ${tritOrders.buy.length}`,
);
if (tritOrders.sell.length > 0) {
  console.log(`Lowest sell price: ${tritOrders.sell[0].price}`);
}
```

### Connecting Agents to the MCP Server
wcapi exposes a stateless Streamable HTTP [Model Context Protocol](https://modelcontextprotocol.io/) endpoint at:

```
https://api.wintercomarkets.space/mcp
```

MCP clients use the same EVE SSO sign-in through standard MCP OAuth discovery—no separate credentials are needed. When a client connects for the first time, it opens your browser to sign in with your EVE character, then stores and refreshes your access token automatically.

**Claude Code example:**

```bash
claude mcp add --transport http wcapi https://api.wintercomarkets.space/mcp
```

Then run `/mcp` inside Claude Code, choose `wcapi`, and complete sign-in in your browser.

For setup instructions for other agents (Claude.ai, Claude Desktop, ChatGPT, Codex, Antigravity, Cursor, VS Code, and generic HTTP MCP clients) and the full list of MCP tools, see [docs/mcp.md](docs/mcp.md).

## Markets
wcapi serves more than one market. Add `?market=<market>` to any endpoint below to choose one; without it you get `primary`. MCP tools take the same `market` argument.

| `market` | Market |
|---|---|
| `primary` (default) | 4-HWWF - WinterCo Central Station |
| `deployment` | X47L-Q - Rogue Threshold |

`deployment` is the current deployment staging market, so it can move to another system. `/api/markets` returns each market's current name, region, system and structure ID.

```bash
curl -H "Authorization: Bearer $(python3 wcapi_login.py token)" \
  "https://api.wintercomarkets.space/api/market/orders/34?market=deployment"
```

## Endpoints
All endpoints use `GET` and require an `Authorization: Bearer <access token>` header. See the [interactive docs](https://api.wintercomarkets.space/docs) or [openapi.json](openapi.json) for full query parameters and response schemas.

| Path | Feature | Returns |
|---|---|---|
| `/api/markets` | any | The markets served, with each one's name and location |
| `/api/freshness` | any | When upstream last refreshed each table the API serves |
| `/api/market/stats` | `MARKETS` | Market stats per type. Filters: `category_id`, `group_id`, `type_id` |
| `/api/market/stats/{type_id}` | `MARKETS` | One type's stats with Jita sell and buy prices |
| `/api/market/orders/{type_id}?side=sell\|buy` | `MARKETS` | Open orders, best price first |
| `/api/market/history/{type_id}?days=30` | `MARKETS` | Daily history (1–730 days) ending at the latest loaded day |
| `/api/market/watchlist` | `MARKETS` | Types the market tracks |
| `/api/doctrines` | `DOCTRINES` | Doctrines with each fit's target, stock and readiness |
| `/api/doctrines/{doctrine_id}` | `DOCTRINES` | One doctrine, including each fit's items |
| `/api/fits/{fit_id}` | `DOCTRINES` | One fit, its items and the doctrines that use it |
| `/api/hit-list` | `DOCTRINES` | The doctrine [Hit List](#hit-list): per item, the units missing to reach the doctrine target and to cover the coming days of sales |

### Hit List
`/api/hit-list` returns the data of the market app's Hit List page: every item the market's doctrine fits use, with its stock, its target, and the units to build or buy. The query parameters are the page's filters, with the page's defaults. Different filters must all match.

| Parameter | Filter on the page | Values | Default |
|---|---|---|---|
| `doctrine_id` | Doctrine | A doctrine ID from `/api/doctrines` | every doctrine |
| `fit_id` | Fit | A fit ID from `/api/doctrines` | every fit |
| `type_id` | Doctrine items | Item type IDs; repeat for several | every item |
| `search` | Search items | Text in the item name, in any case | none |
| `coverage_days` | Days of cover | 1–90; the page offers 7, 14 and 30 | `14` |
| `show` | Show | `needs` (below target or under `coverage_days` of stock), `target` (below target), `coverage` (under `coverage_days` of stock), `all` | `needs` |
| `source` | Source | `all`, `buildable`, `faction_meta` (cannot be built: faction, deadspace and named meta items) | `all` |
| `category` | Categories | Category names such as `Ship`, `Module`, `Charge`; repeat for several | every category |
| `urgency` | Urgency | `all`, `critical` (stock below 20% of target), `understocked` (below 80%), `healthy` (80% or more) | `all` |
| `basis` | Quantity | What `buy_qty` holds: `max` (the larger of both needs), `target` (`need_target`), `coverage` (`need_coverage`) | `max` |
| `include_fits` | Fit breakdown | `true` adds `fits` to each item: every fit that uses it | `false` |

```bash
curl -H "Authorization: Bearer $(python3 wcapi_login.py token)" \
  "https://api.wintercomarkets.space/api/hit-list?urgency=critical&category=Module&category=Charge"
```

Each item has:
- `stock`: units on sale. Interchangeable faction modules are counted together.
- `target_qty`: the largest requirement (units per fit × the fit's target) among the fits in scope. Fits draw on the same stock, so requirements are not added up.
- `need_target`: units missing to reach `target_qty`.
- `need_coverage`: units missing to hold `coverage_days` of sales at the average daily sales of the last 30 days.
- `buy_qty`: the quantity to restock, chosen by `basis`. For EVE Multibuy, write one `type_name<TAB>buy_qty` line per item with `buy_qty` above 0.
- `ships`: the ships whose fits use the item, each with `fits_available`, the complete fits the market stock supports.

`summary` counts the items that match every filter except `show`. When `sales_known` is `false`, the market has no sales history for the last 30 days: `need_coverage` is `null` and `buy_qty` is `need_target`. When `buildable_known` is `false`, `is_buildable` is `null` for every item and `source=buildable` or `source=faction_meta` matches nothing.

## Rate Limits and Best Practices
### Cache times and data freshness
- **Upstream refresh cadence:** Market stats, orders, and doctrine tables refresh hourly; market history refreshes daily. The API syncs from upstream every 5 minutes.
- **HTTP caching:** Every response includes `Cache-Control: private, max-age=300` (5 minutes) and an `ETag` header. Pass your previous `ETag` in the `If-None-Match` header to receive `304 Not Modified` when the response has not changed.
- **Freshness checks:** Data responses include `updated_at` (UTC) for their source table. Query `/api/freshness` before bulk fetches to check whether newer upstream data is available.

### Rate limits
- **Limit:** 300 requests per 10 seconds per IP address (enforced per Cloudflare edge location across `api.wintercomarkets.space`).
- **When exceeded:** returns `429 Too Many Requests` and blocks requests from that IP address for 10 seconds.

### Best practices
- **Respect cache times:** Avoid polling more often than every 5 minutes, and use `If-None-Match` or `/api/freshness` to skip unnecessary transfers.
- **Filter instead of looping:** Use `/api/market/stats` with query filters rather than calling `/api/market/stats/{type_id}` one item at a time.
- **Reuse access tokens:** An access token lasts 1 hour. Let `access_token()` or `wcapi_login.py token` reuse and renew it automatically instead of starting a new browser sign-in.
- **Back off on 429:** Wait at least 10 seconds before retrying if you receive `429 Too Many Requests`.

## Developers

Contributing to wcapi or running the API locally? See the [Developer Guide](docs/developers.md) for local setup, tests, settings, and architecture.

Operating the production server? See the [Deployment Guide](docs/deployment.md).

## License

wcapi is released under the [MIT License](LICENSE).
