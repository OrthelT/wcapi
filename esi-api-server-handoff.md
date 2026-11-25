# ESI API server — handoff

Context for setting up and deploying the ESI API (FastAPI) on a Hetzner Cloud VPS.

## Server

| Item | Value |
|---|---|
| Provider | Hetzner Cloud (server moved into a dedicated project, out of the default project) |
| OS | Ubuntu 26.04.1 LTS, x86_64 |
| IPv4 | `2.28.108.214` |
| IPv6 | `2a01:4f8:c014:a1a1::1` (from the server's `/64`) |
| Hostname for the API | `api.wintercomarkets.space` |
| Login user | `orthel` (sudo group, SSH key auth) |
| Also available | `root` (key auth; root password was reset via Hetzner console) |

Connect from the Mac:

```bash
ssh orthel@2.28.108.214
```

The Mac's host key entry for the server already exists, so no fingerprint prompt should appear.

## Access constraints — read before running anything

- **Temporary passwordless sudo.** Since 2026-11-25, `/etc/sudoers.d/90-orthel-nopasswd` gives `orthel` sudo without a password so Claude can run `sudo -n` over SSH. Remove it when setup is finished: `sudo rm /etc/sudoers.d/90-orthel-nopasswd`. After that, `sudo` prompts again and non-interactive shells must hand sudo commands to the user.
- **fail2ban is installed.** Repeated failed logins ban the source IP for about 10 minutes. The user's IP has already been banned once. If a connection fails with "No route to host", stop retrying and wait, or ask the user to check `fail2ban-client status sshd` from an open session.
- **Never lock out SSH.** Before changing sshd config, firewall rules or the network, make sure the user has a working session open. After the change, confirm that a *new* `ssh orthel@…` connection succeeds before calling it done.
- The Hetzner web console (`>_` in the server page) is the fallback if SSH breaks. It needs the root password, which only the user has.

## Current state

Done:
- `apt full-upgrade` and reboot (kernel `7.0.0-44`, 2026-11-25)
- `ufw`, `fail2ban`, `unattended-upgrades` and `git` installed
- `orthel` created, given sudo, root's `authorized_keys` copied over; key login confirmed
- Hetzner Cloud Firewall attached, allowing inbound TCP 22, 80, 443 and ICMP
- DNS at GoDaddy: `A` and `AAAA` records for `api` point at the server
- SSH hardening: `/etc/ssh/sshd_config.d/00-hardening.conf`. `sshd -T` reports `permitrootlogin no`, `passwordauthentication no`, `kbdinteractiveauthentication no`.
- Deployed per `deploy/README.md` (2026-11-25): `api` user, uv in `/usr/local/bin`, read-only GitHub deploy key, `esi-worker` and `esi-api` running under systemd, Caddy 2.11 with a Let's Encrypt certificate. `https://api.wintercomarkets.space/api/markets/regions` returns 200 with a token and 401 without.
- `orthel` also has Neovim 0.12.6 and tree-sitter in `~/.local/bin`, with the LazyVim config copied from the workstation.

Not done:
- **ufw is inactive.** This is deliberate; the Hetzner firewall is the active layer. Don't enable ufw without asking. If the user wants it, run `ufw allow OpenSSH` and `ufw allow 80,443/tcp` *before* `ufw enable`.
- Remove the temporary passwordless sudo drop-in when setup is finished.

## DNS notes

- The bare `wintercomarkets.space` uses GoDaddy forwarding to the user's Streamlit app. Don't change it.
- Only the `api` subdomain points at this server.

## Deployment

Unit files, the Caddyfile and an env template are in `deploy/`. Step-by-step commands are in
`deploy/README.md`. Summary:

1. System user `api` with home `/opt/esi-api`; code at `/opt/esi-api/app`; writable data at `/opt/esi-api/data`.
2. uv installed to `/usr/local/bin`. Run `uv sync --frozen --no-dev` as `api` with `UV_PYTHON_INSTALL_DIR=/opt/esi-api/python`. Otherwise the venv symlinks into another user's home and the service fails.
3. Settings in `/etc/esi-api.env` (mode 600, owned by root), loaded by systemd `EnvironmentFile`, read in the app via `pydantic-settings`.
4. Two systemd units with hardening (`ProtectSystem=strict`, `ReadWritePaths=/opt/esi-api/data`, etc.):
   - `esi-worker.service` runs `.venv/bin/wcapi-worker` (one process; sole DB writer).
   - `esi-api.service` runs `.venv/bin/uvicorn wcapi.api.main:app --host 127.0.0.1 --port 8000 --workers 2`. The project depends on `uvicorn` directly, not `fastapi[standard]`, so the `fastapi` CLI isn't installed.
5. Caddy from the official apt repo as reverse proxy with automatic TLS (`deploy/Caddyfile`).
6. Deploys: `git pull`, then `uv sync`, then `systemctl restart esi-worker esi-api`.

## Application design constraints

- The API caches EVE ESI data and serves it through an OpenAPI 3 REST API to several frontend apps built by collaborators.
- **The ESI fetcher runs as its own systemd service or timer, not inside the API's `lifespan`.** With multiple workers, in-process schedulers run once per worker, duplicating ESI calls and burning the ESI error limit.
- SQLite/Turso local: enable WAL and a `busy_timeout`. The fetcher is the only writer; API workers only read.
- Turso locks the database file to one process by default. `make_engine` turns on Turso's experimental `multiprocess_wal` feature so the API workers can read while the fetcher is connected. The data is a cache that can be rebuilt from ESI, which limits the risk of using an experimental feature.
- Identity will use EVE SSO, with roles in a DB table mapping character IDs to roles.
- CORS must be configured explicitly. Public read-only data can use `allow_origins=["*"]` without credentials. Authenticated routes need an explicit list of allowed origins.
