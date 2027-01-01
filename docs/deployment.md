# Deploying to the VPS

This guide covers deploying and managing the live production server. For local development, testing, and the full settings reference, see the [Developer Guide](developers.md).

These instructions target Ubuntu 26.04. Use a trusted administrator account with
`sudo` access. Read [What this access allows](#what-this-access-allows) before setup.
Keep an SSH session open and run `cd /` so the service account can access the working directory.

Layout:

| Path | Owner | Contents |
|---|---|---|
| `/opt/esi-api` | `api` | home of the `api` system user |
| `/opt/esi-api/app` | `api` | git checkout and `.venv` |
| `/opt/esi-api/python` | `api` | uv-managed Python used by the venv |
| `/opt/esi-api/data` | `api` | one replica per market (`wcmktnewkeep.db`, `wcmktnorth2.db`), the SDE replica (`sdelite2.db`) and their sync files (the only writable path for the services) |
| `/etc/wcapi` | `root:wcapi-admin`, mode 2770 | folder for the two settings files |
| `/etc/wcapi/esi-api.env` | `root:wcapi-admin`, mode 660 | settings for both services |
| `/etc/wcapi/wcapi-sync.env` | `root:wcapi-admin`, mode 660 | Turso Cloud URL and Turso auth token of each market and of the SDE database, read by `wcapi-sync` only |

Two services run from the same checkout:

- `wcapi-sync` pulls the Turso Cloud changes of each market and of the SDE database into their
  replicas every 5 minutes. It is the only writer. Its first run downloads the databases whole
  (about 214 MB for the primary market, 105 MB for the deployment market and 57 MB for the SDE
  database).
- `esi-api` serves `/api` and `/mcp` on `127.0.0.1:8000` with 2 uvicorn workers. Caddy proxies to it. It
  refuses to start until the primary market's replica file exists. Requests for another market get
  503 until its replica is downloaded.

## First deploy

### 1. Service user and directories

```bash
sudo useradd --system --create-home --home-dir /opt/esi-api --shell /usr/sbin/nologin api
sudo install -d -o api -g api -m 750 /opt/esi-api/data
```

### 2. uv

```bash
curl -LsSf https://astral.sh/uv/install.sh | sudo env UV_INSTALL_DIR=/usr/local/bin UV_NO_MODIFY_PATH=1 sh
uv --version
```

### 3. Repository access

Set `REPO_URL` to the HTTPS clone URL of the public repository. For a private repository,
use an SSH URL and configure a read-only deploy key for the `api` account first.
Verify that the service account can read the repository.

```bash
REPO_URL=https://github.com/OWNER/wcapi.git  # replace OWNER
sudo -u api -H git ls-remote "$REPO_URL" HEAD
```

### 4. Code and virtualenv

```bash
sudo -u api -H git clone "$REPO_URL" /opt/esi-api/app
sudo -u api -H env UV_PYTHON_INSTALL_DIR=/opt/esi-api/python UV_PYTHON_PREFERENCE=only-managed \
  uv sync --directory /opt/esi-api/app --frozen --no-dev --compile-bytecode
```

`UV_PYTHON_INSTALL_DIR` keeps the interpreter under `/opt/esi-api`. Without it the venv links
into another user's home and the services can't start.

### 5. Settings

```bash
sudo groupadd -f wcapi-admin
sudo install -d -o root -g wcapi-admin -m 2770 /etc/wcapi
sudo install -m 660 -o root -g wcapi-admin /opt/esi-api/app/deploy/esi-api.env.example /etc/wcapi/esi-api.env
sudo install -m 660 -o root -g wcapi-admin /opt/esi-api/app/deploy/wcapi-sync.env.example /etc/wcapi/wcapi-sync.env
sudo nano /etc/wcapi/wcapi-sync.env   # set WCAPI_TURSO_*, TURSO_WCMKTNORTH_* and WCAPI_SDE_TURSO_*
```

Type the Turso auth token into the editor rather than passing it on a command line, where it would
land in shell history.

Enable [EVE SSO sign-in](#eve-sso-sign-in) (and issue any service [API tokens](#api-tokens) if needed) once the services run.

### 6. Sync first, then the API

```bash
sudo install -m 644 -t /etc/systemd/system /opt/esi-api/app/deploy/*.service
sudo systemctl daemon-reload
sudo systemctl enable --now wcapi-sync
journalctl -u wcapi-sync -f   # wait for "pull ok" for each market, then Ctrl-C
sudo ls -l /opt/esi-api/data  # wcmktnewkeep.db (about 214 MB) and its sync files

sudo systemctl enable --now esi-api
curl -i http://127.0.0.1:8000/api/freshness  # expect 401 without an access token
```

### 7. Caddy (TLS and reverse proxy)

The supplied Caddyfile targets the hosted API. For another deployment, configure your own hostname in the installed copy before reloading Caddy.

Install from Caddy's apt repo. Check https://caddyserver.com/docs/install#debian-ubuntu-raspbian
in case the commands changed.

```bash
sudo apt install -y debian-keyring debian-archive-keyring apt-transport-https curl
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' \
  | sudo gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' \
  | sudo tee /etc/apt/sources.list.d/caddy-stable.list
sudo chmod o+r /usr/share/keyrings/caddy-stable-archive-keyring.gpg /etc/apt/sources.list.d/caddy-stable.list
sudo apt update && sudo apt install caddy

sudo install -m 644 /opt/esi-api/app/deploy/Caddyfile /etc/caddy/Caddyfile
sudo systemctl reload caddy
journalctl -u caddy --since "5 min ago" | grep -i certificate
```

### 8. Admin tool

Grant the trusted administrator access to read the checkout and journal, then run setup.

```bash
sudo usermod -aG api,systemd-journal "$(id -un)"
sudo /opt/esi-api/app/deploy/wcapi-setup.sh
```

Disconnect and reconnect. Configure [EVE SSO sign-in](#eve-sso-sign-in) (or use [API tokens](#api-tokens) to issue a service token).

### 9. Check from your workstation

Test the hosted API using the [getting started instructions](../README.md#getting-started).
To check caching, repeat an authorized request with the returned `ETag` in the
`If-None-Match` header. Expect HTTP 304 if the response has not changed.


## Adding a market to a running server

A market listed in `settings.toml` is served once `wcapi-sync` has its Turso Cloud settings. After
the version that lists the market is installed:

```bash
sudo nano /etc/wcapi/wcapi-sync.env   # add TURSO_WCMKTNORTH_URL and TURSO_WCMKTNORTH_TOKEN
sudo systemctl restart wcapi-sync
journalctl -u wcapi-sync -f           # wait for "pull ok market=deployment", then Ctrl-C
```

Use a read-only Turso auth token, and write the values without quotes or spaces around `=`. The API
does not need a restart. The admin tool's health checks and "last pull" cover only the primary
market; look for `market=deployment` on its Logs screen to check the deployment market.

## Adding the SDE database to a running server

`is_buildable` in `price_items` is `null` until `wcapi-sync` has the Turso Cloud settings of the SDE
database (`sdelite2`). After the version that reads it is installed:

```bash
sudo nano /etc/wcapi/wcapi-sync.env   # add WCAPI_SDE_TURSO_URL and WCAPI_SDE_TURSO_AUTH_TOKEN
sudo systemctl restart wcapi-sync
journalctl -u wcapi-sync -f           # wait for "pull ok database=sde", then Ctrl-C
```

Use a read-only Turso auth token. The API does not need a restart.

## Managing the server with wcapi-admin

Use `wcapi-admin` to check service status, update or roll back the deployment,
restart services, inspect logs, manage API tokens and change sync or CORS settings.

### Open it

On your workstation, install the launcher once. Run this from a checkout of the repo:

```bash
mkdir -p ~/.local/bin
install -m 755 deploy/wcapi-admin-launcher.sh ~/.local/bin/wcapi-admin
```

If `wcapi-admin` then says "command not found", the folder `~/.local/bin` is not on your PATH. Add it to your PATH, then open a new terminal.

Set the SSH destination in your workstation shell or shell profile. Replace the
example with your login and hostname or an SSH alias.

```bash
export WCAPI_ADMIN_HOST=admin@example.org
wcapi-admin
```

If an update leaves the tool itself unable to start, run `wcapi-admin --rescue` on your
workstation. It asks "Put back the previous version and restart?" and, if you answer `y`,
starts the put-back on the server and says whether both services are running. It can take a few
minutes.

### Permissions

The administrator needs the following permissions. Treat this account as root-equivalent.

| Job | What it needs | Required access |
|---|---|---|
| Service state | nothing special | none |
| Logs | read the journal | group `systemd-journal` |
| Run the tool, read the deployed version | read `/opt/esi-api/app` | group `api`; the checkout is marked safe for git for every account |
| Restart `esi-api`, `wcapi-sync` | manage those two units | polkit rule for group `wcapi-admin`, limited to `start` and `restart` on those two units |
| Check for a new version | run `git fetch` as `api` | one-shot unit `wcapi-fetch` (runs as `api`); the polkit rule lets the group start it |
| Update; put back the previous version | run git and uv as `api`, then install service files and restart as root | one-shot units `wcapi-update` and `wcapi-rollback` (run as `api`). When either succeeds, systemd starts `wcapi-apply` (runs as root). The polkit rule lets the group start `wcapi-update`, `wcapi-rollback` and `wcapi-fetch` only |
| API tokens and settings | write the two settings files | the files live in `/etc/wcapi/` (`root:wcapi-admin`, mode 2770); the files are mode 660 |

The polkit rule does not allow `stop`, `enable`, `disable` or any other unit. The units take no
parameters, and the previous version is kept as a git ref in the checkout
(`refs/wcapi/previous`).

### Set it up

Run the setup script once on the server. Run it inside `tmux` (or `screen`), so a dropped SSH
connection cannot stop it halfway:

```bash
tmux new -s setup
```

**First time only.** The setup script comes with the version that includes the tool, so the
server must download that version before the script exists. This only downloads files and
restarts nothing:

```bash
cd /
sudo -u api -H git -C /opt/esi-api/app pull
```

Then run the setup script, from any directory:

```bash
sudo /opt/esi-api/app/deploy/wcapi-setup.sh
```

The script pulls the latest version and installs packages, creates the group `wcapi-admin` and
adds the user who invoked `sudo`, moves the settings files into `/etc/wcapi`, installs the service files and the
polkit rule, creates `/usr/local/bin/wcapi-admin`, and restarts both services. It saves the
original service files in `/var/lib/wcapi-setup` (readable by root only). It ends with
"Setup is complete. Disconnect and reconnect, then run: wcapi-admin". Reconnect, because a new
group applies only to new sessions. If your workstation reuses SSH connections (`ControlMaster`
in `~/.ssh/config`), reconnecting needs a fresh connection: close the shared one first with
`ssh -O exit "$WCAPI_ADMIN_HOST"`.

If the latest version on GitHub does not include the tool yet, the script stops and says "The latest version on GitHub does not include wcapi-admin yet; merge it into main first, then run this again." Merge the work into `main`, then run the script again.

If the script stops for any other reason, read the message, fix what it names and run it again. Every step is safe to
repeat. Use `--user NAME` for another account or when running directly as root.

Running the script again pulls the latest version first. So if you used the rescue to put back
the previous version, a second run of the script brings back the version you put back.

### Undo

Use undo only on a server that setup migrated from the old layout. On a server deployed fresh from this guide, the saved service files already read `/etc/wcapi`, so there is nothing to go back to: undo says so and changes nothing.

```bash
sudo /opt/esi-api/app/deploy/wcapi-setup.sh --undo
```

This removes the polkit rule and the `wcapi-admin` command, puts back the saved service files,
removes the four one-shot unit files (`wcapi-fetch`, `wcapi-update`, `wcapi-rollback`,
`wcapi-apply`), moves the settings files back to `/etc` (mode 600, root only), restarts both
services, and removes `/var/lib/wcapi-setup`. It leaves the group `wcapi-admin`, the git
`safe.directory` entry and the installed version as they are.

Do not delete the four one-shot unit files from `/etc/systemd/system` by hand while the polkit
rule is installed. With the rule in place and a job's file missing, a member of `wcapi-admin`
could start a temporary unit with that job's name. Use `--undo` to remove everything.

After `--undo`, `.bak` copies of the settings may remain in `/etc/wcapi`. If any remain, undo leaves the `/etc/wcapi` folder in place. They contain
secrets: the Turso auth token and API token digests. The undo message prints the `sudo rm` command
that deletes them.

### What this access allows

**Treat membership in `wcapi-admin`, control of the service account and write access
to the deployed branch as root-equivalent.** The admin group can read the Turso auth token,
replace service settings and restart services. The service account owns the checkout,
and updates and rollbacks install service units from that checkout as root.

Limit these permissions to trusted administrators. Review changes before merging into
the deployment branch. Regular API users only need EVE SSO sign-in (or a scoped API token for headless services). Removing passwordless sudo
alone does not isolate the service account from the deployment process.

## EVE SSO sign-in

With sign-in on, users in the alliances listed in `authorized-users.json` sign in with an EVE
character and need no manual API token. Manual API tokens keep working alongside it for headless services. The root
[README](../README.md#using-the-api) shows what end users do.

### Turn it on

1. At [developers.eveonline.com](https://developers.eveonline.com/), create an application
   (or edit one) with the callback `https://api.wintercomarkets.space/callback` and only the
   `publicData` scope. An application has one callback, so keep a separate application for
   local development.
2. Make a signing key: `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`.
3. Set the four values in the settings file, typing the secrets into the editor:

   ```bash
   sudo nano /etc/wcapi/esi-api.env
   ```

   ```
   WCAPI_EVE_CLIENT_ID=<client ID>
   WCAPI_EVE_CLIENT_SECRET=<secret key>
   WCAPI_PUBLIC_URL=https://api.wintercomarkets.space
   WCAPI_SSO_SIGNING_KEY=<signing key>
   ```

4. Restart the API: `wcapi-admin`, menu entry "Restart". The API log then shows
   `EVE SSO sign-in is on for 8 alliances`.
5. Check from your workstation. The first command prints the sign-in addresses; the second
   opens your browser and ends with "Signed in as ...".

   ```bash
   curl -s https://api.wintercomarkets.space/.well-known/oauth-authorization-server
   uv run wcapi-login
   ```

If the API does not start, its log names the problem: a setting that is missing, a signing
key shorter than 32 characters, or an unreadable `authorized-users.json`.

### Day to day

- **Change which alliances have access:** edit `authorized-users.json` in the repository,
  merge, and run Update in `wcapi-admin`. The API reads the file at startup. Characters of a
  removed alliance lose access when the API restarts.
- **A character leaves a listed alliance:** nothing to do. wcapi asks ESI again each time a
  refresh token is exchanged, at least once an hour.
- **Sign everyone out:** change `WCAPI_SSO_SIGNING_KEY` and restart the API. One sign-in can't
  be revoked on its own, because sign-ins are not stored.
- **See who signed in:** the API log has a line per sign-in and per refusal, with the
  character name and ID.
- **Hosted clients (claude.ai, ChatGPT connectors, Antigravity):** their callback address must
  be in `WCAPI_SSO_REDIRECT_ALLOWLIST`. The default lists Claude's two addresses, ChatGPT's
  fixed one and Antigravity's two. ChatGPT may show a different address for your connector; add
  that exact address. Clients on the user's own machine (Claude Code, Codex, `wcapi-login`) and
  wcapi's own docs page need no entry.

### What sign-in does and does not protect

- Anyone can register a client, but a client can receive a sign-in only on `localhost` or on
  an address in the allowlist.
- A hosted client shows a wcapi page first that names the site receiving the sign-in, because
  anyone can send a user a sign-in link and EVE's page names only wcapi. The sign-in completes
  only in the browser that approved on that page. Clients on the user's own machine and wcapi's
  own docs page go straight to EVE.
- Renewing a sign-in does not cancel the refresh token it replaces. A copied refresh token works until
  it expires (30 days) or the signing key changes, as long as the character stays in a listed
  alliance.
- **ESI outages:** ESI being down does not sign users out. A refresh token exchange reuses the
  alliance ESI confirmed within the last `WCAPI_ESI_GRACE_HOURS` hours (default `24`; set to `0`
  to refuse every refresh during an ESI outage). New sign-ins fail until ESI is back.
- `/callback` and `/register` take requests from anyone. The Cloudflare rate limit covers them.

## API tokens

Every API route needs a bearer credential: an access token from EVE SSO sign-in (above) or an API token you
issue here for a service that can't sign in with EVE or should reach only some features.
The way to issue, change and revoke API tokens on the production server is `wcapi-admin`, menu
entry "API tokens". The tool restarts the API for you
after each change.

- **New** asks for a name and shows a checkbox for each feature. It then shows the API token once,
  in a highlighted box. Copy it before you leave the screen.
- **Change access** edits the features and keeps the same API token.
- **Replace** issues a new API token with the same name and access. The old API token stops working.
  Use it when an API token is lost or leaked.
- **Revoke** deletes an API token.

| Feature | Routes it unlocks |
|---|---|
| `MARKETS` | `/api/market/*` and MCP market tools |
| `DOCTRINES` | `/api/doctrines*`, `/api/fits/*` and MCP doctrine tools |
| none | `/api/freshness` and `get_freshness` only (every valid credential can call it) |

Send the new API token to the recipient privately. The server keeps only its SHA-256 digest, so if the
API token is lost, replace it. Each username can hold one API token. Names can use letters, digits, `.`,
`_` and `-`.

Verify a newly issued API token with:

```bash
curl -i -H "Authorization: Bearer <API token>" https://api.wintercomarkets.space/api/freshness
```

### Token commands

The `wcapi-token` command does the same jobs from a shell. It edits the `WCAPI_API_TOKENS` line
of the API's settings file, `/etc/wcapi/esi-api.env`. Members of the `wcapi-admin` group can
write that file, so no `sudo` is needed. Run these on the **API server**, then restart the API.

```bash
/opt/esi-api/app/.venv/bin/wcapi-token add alice-frontend MARKETS DOCTRINES   # prints the API token once
/opt/esi-api/app/.venv/bin/wcapi-token set-features alice-frontend MARKETS    # change access, keep the API token
/opt/esi-api/app/.venv/bin/wcapi-token replace alice-frontend                 # new API token, same access
/opt/esi-api/app/.venv/bin/wcapi-token revoke alice-frontend                  # delete an API token
/opt/esi-api/app/.venv/bin/wcapi-token list                                   # who has an API token, and their features
systemctl restart esi-api                                                     # after any change
```

The command prints the API token once:

```
Added 'alice-frontend' with features: DOCTRINES MARKETS
Token: 3q2-Xv...
```

### Common errors

| Message | Cause and fix |
|---|---|
| `Can't read /etc/wcapi/esi-api.env. Your account needs the wcapi-admin group.` | Your account is not in the group, or your session is older than the membership. Disconnect and reconnect. |
| `/etc/wcapi/esi-api.env does not exist.` | You ran it on your workstation. SSH to the server, or pass `--env-file .env`. |
| `'alice-frontend' already has a token.` | Revoke the old API token first, or use `replace`. |
| `The key for '<caller>' ... is not a SHA-256 digest` | The file still has the `<digest>` placeholder from the example. Remove that entry from `/etc/wcapi/esi-api.env`. |
| `curl` returns 401 | The API hasn't been restarted, or the API token was mistyped. |
| `curl` returns 403 | The API token lacks the feature that route needs. |

### How tokens are stored

`WCAPI_API_TOKENS` is one JSON object on one line that maps the SHA-256 hex digest of each
API token to its user:

```
WCAPI_API_TOKENS={"<digest>":{"username":"alice-frontend","features":["DOCTRINES","MARKETS"]}}
```

Keep settings files private. The API stores only SHA-256 digests of API tokens. The API
refuses to start if a key is not a 64-character lowercase hex digest. With `WCAPI_API_TOKENS` empty
and EVE SSO sign-in off, every request gets 401. `wcapi-token` writes this line for you; you don't need to
edit it by hand.

## Cloudflare and the Hetzner firewall

The hosted API is behind Cloudflare's proxy (`api` is a proxied DNS record). Three settings work
together, and only the Caddyfile is installed from this repository:

- **Hetzner firewall `web`**: accepts ports 80 and 443 only from Cloudflare's ranges, so a client
  cannot skip the rate limit by connecting to the server's address. SSH and ICMP stay open.
- **Rate limit** (`deploy/cloudflare-rate-limit.json`): Cloudflare answers 429 for 10 seconds to an IP
  address that sends more than 300 requests to `api.wintercomarkets.space` in 10 seconds. It
  counts per IP address and per Cloudflare location, so many clients together can still
  overload the API.
- **Caddyfile**: takes the client address from Cloudflare's `CF-Connecting-IP` header and passes
  it to the API, so the API log shows clients instead of Cloudflare.

Create the rate limit once, from your workstation. `--validate-only` checks it without saving:

```bash
cf rulesets create -z wintercomarkets.space --body @deploy/cloudflare-rate-limit.json --validate-only
cf rulesets create -z wintercomarkets.space --body @deploy/cloudflare-rate-limit.json
cf rulesets entrypoint get http_ratelimit -z wintercomarkets.space  # show the current rule
```

The Free plan allows one rate limiting rule, with a 10-second period and a 10-second block.

Cloudflare rarely changes its ranges. When it does, requests through a new range time out.
Compare `cf ips list` with the firewall (`hcloud firewall describe web`) and `deploy/Caddyfile`,
and update both.

## Updating

Use `wcapi-admin` → Update. **If this server has not run `deploy/wcapi-setup.sh` yet, do not use the commands below; run the setup script, which performs the first rollout.** Start with the "First time only" step in "Set it up": the script is not on the server until then.

The update only fast-forwards. If the checkout on the server has local changes, the tool says so
and stops. If an update changes a file in `deploy/` that `wcapi-apply` does not install (the
Caddyfile, the polkit rule, the setup script), the screen lists it under "Needs a one-time manual
step". Install that file by hand, as in "Without the tool".

### Without the tool

Use these only on a server that has finished setup, when the tool cannot start. They need password `sudo`.

```bash
sudo -u api -H git -C /opt/esi-api/app pull
sudo -u api -H env UV_PYTHON_INSTALL_DIR=/opt/esi-api/python UV_PYTHON_PREFERENCE=only-managed \
  uv sync --directory /opt/esi-api/app --frozen --no-dev --compile-bytecode
sudo install -m 644 -t /etc/systemd/system /opt/esi-api/app/deploy/*.service
sudo systemctl daemon-reload
sudo systemctl restart wcapi-sync esi-api
```

If the Caddyfile changed, reinstall it as in step 7 and run `sudo systemctl reload caddy`. If
the polkit rule changed, install it with
`sudo install -m 644 /opt/esi-api/app/deploy/48-wcapi-admin.rules /etc/polkit-1/rules.d/`.

## Manual checklist after setup

Use a fresh SSH session so group changes apply.

Open `wcapi-admin` from your workstation and check each job. None should ask for a password.

- [ ] Status: Home shows the API and the data sync as running, and the deployed version.
- [ ] Update: "check for a new version" works; "Update now" finishes (or says "up to date") and
      the health check passes.
- [ ] Put back the previous version: after an update, "Put back previous version" runs and the
      health check passes.
- [ ] Reinstall a service file: an update that changes a service file installs it (the step list
      shows "Install service files").
- [ ] Restart: restart the API, the data sync and both; each ends with a passing health check.
- [ ] Logs: API, Data sync and Updates each show lines; "Errors only" works.
- [ ] API tokens: create one, change its access, replace it, revoke it; each restarts the API.
- [ ] EVE sign-in, if it is on: `uv run wcapi-login` on your workstation ends with "Signed in
      as ..." and prints a `curl` command; that command returns 200.
- [ ] Settings: change the minutes between pulls and save; the data sync restarts and the check
      passes. Change it back.
- [ ] Rescue: `wcapi-admin --rescue` on your workstation answers `n` and changes nothing.
