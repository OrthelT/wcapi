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
| `/etc/wcapi` | `root:wcapi-admin`, mode 2770 | folder for the two settings files |
| `/etc/wcapi/esi-api.env` | `root:wcapi-admin`, mode 660 | settings for both services |
| `/etc/wcapi/wcapi-sync.env` | `root:wcapi-admin`, mode 660 | Turso Cloud URL and token, read by `wcapi-sync` only |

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
sudo groupadd -f wcapi-admin
sudo install -d -o root -g wcapi-admin -m 2770 /etc/wcapi
sudo install -m 660 -o root -g wcapi-admin /opt/esi-api/app/deploy/esi-api.env.example /etc/wcapi/esi-api.env
sudo install -m 660 -o root -g wcapi-admin /opt/esi-api/app/deploy/wcapi-sync.env.example /etc/wcapi/wcapi-sync.env
sudo nano /etc/wcapi/wcapi-sync.env   # set WCAPI_TURSO_URL and WCAPI_TURSO_AUTH_TOKEN
```

Type the Turso token into the editor rather than passing it on a command line, where it would
land in shell history.

Issue API tokens with `wcapi-token` (see "API tokens" below) once the services run.

### 6. Sync first, then the API

```bash
sudo install -m 644 -t /etc/systemd/system /opt/esi-api/app/deploy/*.service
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

### 9. Admin tool

```bash
sudo /opt/esi-api/app/deploy/wcapi-setup.sh
```

Then disconnect and reconnect. See "Managing the server with wcapi-admin" for what the script does.

## Managing the server with wcapi-admin

`wcapi-admin` is a screen tool that runs on the server as the `orthel` account. It replaces the
`sudo` commands for the routine jobs: see what is running, update, put back the previous
version, restart, read logs, manage API tokens and change settings. The top-level `README.md`
describes its menu.

### Open it

On your workstation, install the launcher once. Run this from a checkout of the repo:

```bash
mkdir -p ~/.local/bin
install -m 755 deploy/wcapi-admin-launcher.sh ~/.local/bin/wcapi-admin
```

If `wcapi-admin` then says "command not found", the folder `~/.local/bin` is not on your PATH. Add it to your PATH, then open a new terminal.

Then type `wcapi-admin`. The launcher opens an SSH session to `orthel@2.28.108.214` and starts
the tool. To reach another server, set `WCAPI_ADMIN_HOST` (for example
`WCAPI_ADMIN_HOST=orthel@other.example wcapi-admin`).

If an update leaves the tool itself unable to start, run `wcapi-admin --rescue` on your
workstation. It asks "Put back the previous version and restart?" and, if you answer `y`,
starts the put-back on the server and says whether both services are running. It can take a few
minutes.

### Permissions

The `orthel` account does these jobs without `sudo`. Each one has the narrowest grant that
works. Together they still let a determined member of `wcapi-admin` become root: read "What this
access allows" below before you rely on them.

| Job | What it needs | How `orthel` gets it |
|---|---|---|
| Service state | nothing special | none |
| Logs | read the journal | group `systemd-journal` (already a member) |
| Run the tool, read the deployed version | read `/opt/esi-api/app` | group `api` (already a member); the checkout is marked safe for git for every account |
| Restart `esi-api`, `wcapi-sync` | manage those two units | polkit rule for group `wcapi-admin`, limited to `start` and `restart` on those two units |
| Check for a new version | run `git fetch` as `api` | one-shot unit `wcapi-fetch` (runs as `api`); the polkit rule lets the group start it |
| Update; put back the previous version | run git and uv as `api`, then install service files and restart as root | one-shot units `wcapi-update` and `wcapi-rollback` (run as `api`). When either succeeds, systemd starts `wcapi-apply` (runs as root). The polkit rule lets the group start `wcapi-update`, `wcapi-rollback` and `wcapi-fetch` only |
| Tokens and settings | write the two settings files | the files live in `/etc/wcapi/` (`root:wcapi-admin`, mode 2770); the files are mode 660 |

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
adds `orthel`, moves the settings files into `/etc/wcapi`, installs the service files and the
polkit rule, creates `/usr/local/bin/wcapi-admin`, and restarts both services. It saves the
original service files in `/var/lib/wcapi-setup` (readable by root only). It ends with
"Setup is complete. Disconnect and reconnect, then run: wcapi-admin". Reconnect, because a new
group applies only to new sessions. If your workstation reuses SSH connections (`ControlMaster`
in `~/.ssh/config`), reconnecting needs a fresh connection: close the shared one first with
`ssh -O exit orthel@2.28.108.214`.

If the latest version on GitHub does not include the tool yet, the script stops and says "The latest version on GitHub does not include wcapi-admin yet; merge it into main first, then run this again." Merge the work into `main`, then run the script again.

If the script stops for any other reason, read the message, fix what it names and run it again. Every step is safe to
repeat. To set up another account, add `--user NAME`.

Running the script again pulls the latest version first. So if you used the rescue to put back
the previous version, a second run of the script brings back the version you put back.

### Undo

Use undo only on a server that setup migrated from the old layout. On a server deployed fresh from this README, the saved service files already read `/etc/wcapi`, so undo would move the settings to `/etc` and the services would not start. Do not use undo there.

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
passwords: the Turso credential and API tokens. The undo message prints the `sudo rm` command
that deletes them.

### What this access allows

Read this before you give anyone the `wcapi-admin` group, and before you remove the passwordless
`sudo` rule.

**Membership of `wcapi-admin` is root-equivalent for a determined person.** The tool keeps the
owner to the routine jobs, but it does not stop someone who sets out to become root. The path,
one step after another:

1. A member writes the settings files in `/etc/wcapi` (the job the group exists for). The
   services take those files as their environment, so a line such as `PYTHONPATH=...` or
   `LD_PRELOAD=...` makes the API or the data sync run the member's own code as the `api` account
   at the next restart. The member may start that restart.
2. While a check for a new version, an update or a put-back runs, that code (same `api` account)
   reaches the job's writable view of `/opt/esi-api` through `/proc/<job pid>/root` and changes
   the checkout.
3. It changes a service file in `deploy/`. At the next update or put-back that succeeds,
   `wcapi-apply` installs that file as root and restarts the service, so the member's code runs
   as root.

This stays true until a follow-up separates the account the services run as from the account
that writes the checkout. **That follow-up must land before you remove
`/etc/sudoers.d/90-orthel-nopasswd`.** Until then, removing the rule does not keep a determined
member of `wcapi-admin` from root.

Also know:

- **Anyone who gets into the `orthel` account can do every job above without a password**, and,
  by the path above, become root. Today that account can already do anything as root without a
  password.
- **The `orthel` account can read `/etc/wcapi/*.env` directly.** The files hold the token
  digests (not the tokens) and the Turso credential. The tool never shows the credential, but
  the file is readable.
- **`wcapi-apply` installs service files from the checkout as root.** A person who can push to
  GitHub `main` gets root at the next update. This is the price of "Update reinstalls a changed
  service file by itself"; without it, a service-file change is a manual `sudo` step.
- **The `api` account can become root at the next update.** `wcapi-apply` installs service
  files from a directory the `api` account owns. The two running services cannot write there
  directly (`ProtectSystem=strict`), but step 2 above gets round that. So a break-in to the API
  or the data sync also leads to root.
- **Members of `wcapi-admin` can replace entries in `/etc/wcapi`** (mode 2770). A member could
  point a settings file at any other file that root can read. systemd reads it as root at the
  next restart: its valid `KEY=VALUE` lines enter the service's environment, and systemd writes
  the lines it rejects to the journal. The member can then read those lines, including from the
  journal.
- **Removing `/etc/sudoers.d/90-orthel-nopasswd` is your decision**, after the follow-up above
  has landed and after you have checked the tool on the server with the "Manual checklist after
  setup" below. Password `sudo` stays for first-time installation, Caddy, OS updates and the
  firewall.

## API tokens

Use `wcapi-admin`, menu entry "API tokens". The full instructions, including the `wcapi-token`
command for use without the tool, are in the repo's top-level `README.md`, section "API
tokens".

## Updating

Use wcapi-admin → Update. **If this server has not run `deploy/wcapi-setup.sh` yet, do not use the commands below; run the setup script, which performs the first rollout.** Start with the "First time only" step in "Set it up": the script is not on the server until then.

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

Walk this once as `orthel`, in a fresh SSH session (so the new group applies). First rename the
passwordless rule so nothing can fall back on it:

```bash
sudo mv /etc/sudoers.d/90-orthel-nopasswd /etc/sudoers.d/90-orthel-nopasswd.off
```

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
- [ ] Settings: change the minutes between pulls and save; the data sync restarts and the check
      passes. Change it back.
- [ ] Rescue: `wcapi-admin --rescue` on your workstation answers `n` and changes nothing.

When all pass, rename the file back. Delete it only after the follow-up in "What this access
allows" has landed:

```bash
sudo mv /etc/sudoers.d/90-orthel-nopasswd.off /etc/sudoers.d/90-orthel-nopasswd
```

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

Then create `/etc/wcapi/esi-api.env` and `/etc/wcapi/wcapi-sync.env` as in step 5, and run step 6.
`/etc/wcapi/esi-api.env` must no longer set `WCAPI_DATABASE_URL`, or the API keeps reading the old
database. When the new API works, remove the prototype database:
`sudo rm /opt/esi-api/data/wcapi.db*`.
