# MCP Server Guide

wcapi exposes a stateless Streamable HTTP [Model Context Protocol](https://modelcontextprotocol.io/) endpoint at:

```
https://api.wintercomarkets.space/mcp
```

For a local development server, use `http://localhost:8000/mcp`.

## Authentication

The MCP server uses the same EVE SSO sign-in as the REST API—no separate credentials are required. Access is available to EVE Online characters in alliances listed in [authorized-users.json](../authorized-users.json).

wcapi implements standard MCP OAuth discovery (`/.well-known/oauth-protected-resource/mcp`) and dynamic client registration (`/register`):

- **Local clients** (such as Claude Code, Codex, Cursor, or VS Code) receive the sign-in callback on `localhost`, which is always allowed.
- **Hosted clients** (such as claude.ai, ChatGPT connectors, and Antigravity) redirect to an allowlisted HTTPS callback URL and show a wcapi approval page naming the receiving client before redirecting to EVE SSO.

An access token lasts 1 hour and a refresh token lasts 30 days from last use. Your MCP client handles refreshing the access token automatically.

## Connecting Clients

### Claude Code

Add the server from your terminal:

```bash
claude mcp add --transport http wcapi https://api.wintercomarkets.space/mcp
```

Then run `/mcp` inside Claude Code, choose `wcapi`, and complete EVE SSO sign-in in the browser window that opens.

Equivalent JSON configuration (for `.mcp.json` or Claude Code settings):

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

### Claude.ai and Claude Desktop

1. Open **Settings → Connectors** (or **Integrations**) and add a custom connector.
2. Enter `https://api.wintercomarkets.space/mcp` as the remote MCP server URL.
3. Click **Connect**, approve the wcapi consent prompt, and sign in with an authorized EVE character.

Claude's callback URLs (`claude.ai` and `claude.com`) are allowlisted by default.

### ChatGPT

1. Open **Settings → Connectors** (with Developer Mode or custom MCP connectors enabled) and create a new connector.
2. Set the MCP Server URL to `https://api.wintercomarkets.space/mcp` and choose **OAuth** authentication.
3. Approve the wcapi consent prompt and sign in with an authorized EVE character.

ChatGPT's standard callback URL (`https://chatgpt.com/connector_platform_oauth_redirect`) is allowlisted by default. If ChatGPT generates a different per-connector callback URL for your workspace, ask a server administrator to add it to `WCAPI_SSO_REDIRECT_ALLOWLIST` (see the [Deployment Guide](deployment.md#day-to-day)).

### Codex CLI

Add the server using the Codex CLI:

```bash
codex mcp add wcapi --url https://api.wintercomarkets.space/mcp
```

Or add it to `~/.codex/config.toml`:

```toml
[mcp_servers.wcapi]
url = "https://api.wintercomarkets.space/mcp"
```

When connecting, Codex opens your browser to complete EVE SSO sign-in on `localhost`.

### Antigravity

Add a remote HTTP MCP server with the URL `https://api.wintercomarkets.space/mcp` and complete the OAuth sign-in prompt in your browser. Antigravity's callback URLs are allowlisted by default.

### Cursor, VS Code, and Other HTTP MCP Clients

Any MCP client that supports **Streamable HTTP** and **MCP OAuth** can connect using the server URL alone:

- **Cursor** (`.cursor/mcp.json` or `~/.cursor/mcp.json`):
  ```json
  {
    "mcpServers": {
      "wcapi": {
        "url": "https://api.wintercomarkets.space/mcp"
      }
    }
  }
  ```
- **VS Code** (`.vscode/mcp.json`):
  ```json
  {
    "servers": {
      "wcapi": {
        "type": "http",
        "url": "https://api.wintercomarkets.space/mcp"
      }
    }
  }
  ```

When the client first connects without an access token, wcapi returns HTTP 401 pointing to `/.well-known/oauth-protected-resource/mcp`, prompting the client to register and start the browser OAuth flow.

## Available Tools

All tools are read-only and share the same underlying queries and readiness calculations as the REST API. EVE SSO sign-in grants access to all features (`MARKETS` and `DOCTRINES`).

Every tool except `list_markets` takes an optional `market` argument: `primary` (4-HWWF, the default) or `deployment` (X47L-Q). Ask your agent for the market by name, for example "what is low on stock in X47?".

| Tool | Feature | Purpose |
|---|---|---|
| `list_markets` | any | The markets served, with each one's name and location |
| `get_freshness` | any | Upstream refresh timestamps for each served table |
| `search_market_items` | `MARKETS` | Search market stats by name, category or group (sorted, bounded) |
| `get_market_item` | `MARKETS` | One item's market stats with Jita comparison and markup % |
| `get_order_book` | `MARKETS` | Top open sell and/or buy orders for one item |
| `get_market_history` | `MARKETS` | Daily price and volume history plus summary statistics |
| `get_watchlist` | `MARKETS` | Filtered list of watched market items |
| `get_low_stock_items` | `MARKETS` | Actively traded items with low days of supply remaining |
| `get_market_movers` | `MARKETS` | Unusual price changes or volume surges vs. a baseline window |
| `price_items` | `MARKETS` | Batch-price a list of items locally vs. Jita with stock warnings, and whether each can be built ([`is_buildable`](#is_buildable-in-price_items)) |
| `list_doctrines` | `DOCTRINES` | Doctrines and fit readiness (optional `only_below_target` filter) |
| `get_doctrine` | `DOCTRINES` | One doctrine by ID or name, including item stock |
| `get_fit` | `DOCTRINES` | One fit by ID or name, its items and the doctrines that use it |
| `get_doctrine_gaps` | `DOCTRINES` | Fits below target ranked by readiness, with bottleneck items and units needed |
| `get_doctrine_item_demand` | `DOCTRINES` | Deduplicated bottleneck item demand aggregated across understocked fits |
| `get_item_doctrine_usage` | `DOCTRINES` | Reverse lookup of every doctrine and fit that uses an item |
| `get_fit_cost` | `DOCTRINES` | Full fitted ship cost (hull + fittings), local vs. Jita |
| `get_hit_list` | `DOCTRINES` | The market app's Hit List: per doctrine item, the units to build or buy to reach the doctrine target and to cover days of sales, with the page's filters |

### `is_buildable` in `price_items`

Each item in a `price_items` response has `is_buildable`, so that an agent can split a list into items to build and items to import.

| Value | Meaning |
|---|---|
| `true` | The item can be manufactured from a blueprint: build it |
| `false` | The item cannot be manufactured, or is not practical to build (such as faction modules): import it |
| `null` | Unknown: the item is not in the SDE database, has no value there, or the server has no SDE data. Do not treat it as `false` |

The value is `sdetypes.is_buildable` from the SDE database. It is the same in every market and does not depend on prices or stock, so an item with `found: false` can still have it. An item requested by `type_name` that the market does not track is looked up by its exact name in the SDE database; its `type_id` in the response stays `null`.

```json
{
  "type_id": 34,
  "type_name": "Tritanium",
  "quantity": 10000,
  "found": true,
  "is_buildable": false,
  "local_unit_price": 4.5,
  "local_total": 45000.0,
  "jita_sell_unit_price": 4.25,
  "jita_sell_total": 42500.0,
  "jita_buy_unit_price": 4.1,
  "jita_buy_total": 41000.0,
  "local_stock": 500000,
  "exceeds_local_stock": false
}
```
