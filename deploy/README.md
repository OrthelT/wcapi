# Deploying to the VPS

Target: Ubuntu 26.04 at `api.wintercomarkets.space`. Run these as `orthel`; `sudo` prompts for
your password. Keep an SSH session open throughout. Run `cd /` first: commands run as `api`
fail if the current directory is your home, which `api` can't read.

Layout:

| Path | Owner | Contents |
|---|---|---|
| `/opt/esi-api` | `api` | home of the `api` system user |
| `/opt/esi-api/app` | `api` | git checkout and `.venv` |
| `/opt/esi-api/python` | `api` | uv-managed Python used by the venv |
| `/opt/esi-api/data` | `api` | replica `wcmktnewkeep.db` and its sync files (the only writable path for the services) |
| `/etc/esi-api.env` | `root`, mode 600 | settings for both services |
| `/etc/wcapi-sync.env` | `root`, mode 600 | Turso Cloud URL and token, read by `wcapi-sync` only |

Two services run from the same checkout:

- `wcapi-sync` pulls Turso Cloud changes into the replica every 5 minutes. It is the only writer.
  Its first run downloads the whole database (about 214 MB).
- `esi-api` serves `/api` on `127.0.0.1:8000` with 2 uvicorn workers. Caddy proxies to it. It
  refuses to start until the replica file exists.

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

### 3. Deploy key (the repo is private)

```bash
sudo -u api install -d -m 700 /opt/esi-api/.ssh
sudo -u api ssh-keygen -t ed25519 -N "" -C wcapi-deploy -f /opt/esi-api/.ssh/id_ed25519
sudo cat /opt/esi-api/.ssh/id_ed25519.pub
```

Add the printed key on GitHub as a read-only deploy key (repo Settings → Deploy keys), or from
your workstation: `gh repo deploy-key add key.pub --title vps-api` with the key saved to `key.pub`.
Then accept GitHub's host key and confirm access:

```bash
sudo -u api -H ssh -o StrictHostKeyChecking=accept-new -T git@github.com
# Expect: "Hi OrthelT/wcapi! You've successfully authenticated..."
```

### 4. Code and virtualenv

```bash
sudo -u api -H git clone git@github.com:OrthelT/wcapi.git /opt/esi-api/app
sudo -u api -H env UV_PYTHON_INSTALL_DIR=/opt/esi-api/python UV_PYTHON_PREFERENCE=only-managed \
  uv sync --directory /opt/esi-api/app --frozen --no-dev --compile-bytecode
```

`UV_PYTHON_INSTALL_DIR` keeps the interpreter under `/opt/esi-api`. Without it the venv links
into another user's home and the services can't start.

### 5. Settings

```bash
sudo install -m 600 -o root -g root /opt/esi-api/app/deploy/esi-api.env.example /etc/esi-api.env
sudo install -m 600 -o root -g root /opt/esi-api/app/deploy/wcapi-sync.env.example /etc/wcapi-sync.env
sudo nano /etc/wcapi-sync.env   # set WCAPI_TURSO_URL and WCAPI_TURSO_AUTH_TOKEN
sudo nano /etc/esi-api.env      # set WCAPI_API_TOKENS (see "API tokens" below)
```

Type the Turso token into the editor rather than passing it on a command line, where it would
land in shell history.

### 6. Sync first, then the API

```bash
sudo install -m 644 -t /etc/systemd/system \
  /opt/esi-api/app/deploy/wcapi-sync.service /opt/esi-api/app/deploy/esi-api.service
sudo systemctl daemon-reload
sudo systemctl enable --now wcapi-sync
journalctl -u wcapi-sync -f   # wait for "pull ok", then Ctrl-C
sudo ls -l /opt/esi-api/data  # wcmktnewkeep.db (about 214 MB) and its sync files

sudo systemctl enable --now esi-api
curl -s -H "Authorization: Bearer <your token>" http://127.0.0.1:8000/api/freshness
```

### 7. Caddy (TLS and reverse proxy)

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

### 8. Check from your workstation

```bash
URL=https://api.wintercomarkets.space/api/market/watchlist
AUTH="Authorization: Bearer <your token>"
curl -si --compressed -H "$AUTH" "$URL" | grep -iE '^(HTTP|etag|cache-control|content-encoding)'

# Conditional request through Caddy should return 304:
ETAG=$(curl -si --compressed -H "$AUTH" "$URL" | awk -F': ' 'tolower($1)=="etag"{print $2}' | tr -d '\r')
curl -si --compressed -H "$AUTH" -H "If-None-Match: $ETAG" "$URL" | head -1
```

Caddy's `encode` adds `-zstd` or `-gzip` to the ETag on compressed responses and removes the
suffix from incoming `If-None-Match`, so the app's comparison still matches. Checked on
2026-11-25: the second request returns 304.

## API tokens

`/etc/esi-api.env` sets `WCAPI_API_TOKENS`: one JSON object on one line that maps the SHA-256 hex
digest of each bearer token to its user. The file never holds a token itself.

```
WCAPI_API_TOKENS={"<digest>":{"username":"alice-frontend","features":["MARKETS","DOCTRINES"]},"<digest>":{"username":"bob-dashboard","features":["MARKETS"]}}
```

Issue a token on your workstation, from the repo:

```bash
uv run python -c 'import secrets, hashlib; t = secrets.token_urlsafe(32); print("token: ", t); print("digest:", hashlib.sha256(t.encode()).hexdigest())'
```

Send the token to the caller. Add the digest to `WCAPI_API_TOKENS` with a `username` that names
the caller and the `features` they need (`MARKETS`, `DOCTRINES`, or none for `/api/freshness`
only). To revoke a token, delete its entry. Then:

```bash
sudo systemctl restart esi-api
journalctl -u esi-api --since "1 min ago" --no-pager | tail
```

The API refuses to start if a key is not a 64-character lowercase hex digest, and logs a warning
at startup if `WCAPI_API_TOKENS` is empty.

## Updating

```bash
sudo -u api -H git -C /opt/esi-api/app pull
sudo -u api -H env UV_PYTHON_INSTALL_DIR=/opt/esi-api/python UV_PYTHON_PREFERENCE=only-managed \
  uv sync --directory /opt/esi-api/app --frozen --no-dev --compile-bytecode
sudo systemctl restart wcapi-sync esi-api
```

If a file in `deploy/` changed, reinstall it as in steps 6–7 and run `sudo systemctl daemon-reload`
(units) or `sudo systemctl reload caddy` (Caddyfile) before restarting.

## Migrating from the ESI prototype

For a server set up with the old `esi-worker` service (git tag `prototype-esi`):

```bash
cd /
sudo systemctl disable --now esi-worker
sudo rm /etc/systemd/system/esi-worker.service

sudo -u api -H git -C /opt/esi-api/app pull
sudo -u api -H env UV_PYTHON_INSTALL_DIR=/opt/esi-api/python UV_PYTHON_PREFERENCE=only-managed \
  uv sync --directory /opt/esi-api/app --frozen --no-dev --compile-bytecode
```

Then replace `/etc/esi-api.env` and create `/etc/wcapi-sync.env` as in step 5, and run step 6.
`/etc/esi-api.env` must no longer set `WCAPI_DATABASE_URL`, or the API keeps reading the old
database. When the new API works, remove the prototype database:
`sudo rm /opt/esi-api/data/wcapi.db*`.
