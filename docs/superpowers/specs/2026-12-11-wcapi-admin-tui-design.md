# wcapi admin: a screen-based tool for managing the production API

Date: 2026-12-11. Status: approved by the owner on 2026-12-11, then revised after a builder
check. The revisions are listed in "Changes after the builder check" at the end.

## Intent

The owner maintains the production API at `api.wintercomarkets.space` and does not want routine
server management to depend on remembering bash syntax. (The owner does use bash at times; the
problem is the amount of syntax the routine jobs need.) Today every maintenance job is a `sudo` command copied from
`deploy/README.md`. This design replaces those commands with one screen-based tool, `wcapi
admin`, driven with arrow keys and Enter.

Owner's words: "a simple tui interface", "beautiful", "intuitive", "include configuration
options where options exist, such as when generating a token (DOCTRINES, Markets)", and "Orthel
account should be able to manage routine tasks without sudo."

## Goals

1. The owner can do each job below without typing a command, a path, or a password.
2. Every option that exists is shown as a choice (checkbox, toggle, number field), never as
   text to remember.
3. The `orthel` account does these jobs with no `sudo`. The blanket passwordless `sudo` rule
   (`/etc/sudoers.d/90-orthel-nopasswd`) is no longer needed for them.
4. Every action ends with a plain-language result: what happened, and what to do if it failed.

Jobs in scope:

| Job | Today |
|---|---|
| See whether the API and the data sync are running, and which version is deployed | several `systemctl` / `git` commands |
| Update to the latest version on GitHub `main` | three `sudo` commands |
| Put back the previous version after a bad update | manual `git checkout` |
| Reinstall a service file when an update changes it | `sudo install` + `daemon-reload` |
| Restart the API, the data sync, or both | `sudo systemctl restart` |
| Read logs | `sudo journalctl` |
| List, create, change, replace and revoke API tokens | `sudo wcapi-token`, then restart |
| Change settings: minutes between data pulls, allowed browser origins, Turso credential | `sudo nano` |

## Non-goals

- First-time server installation, Caddy (web server) changes, OS updates, firewall, SSH setup.
  These stay manual and keep using password `sudo`.
- Changing the Turso database address. A different database needs the local copy rebuilt
  (about 214 MB, with the API down meanwhile), which this tool does not do. The tool shows the
  address read-only.
- Managing more than one server.
- Reloading tokens without an API restart.
- Changing `WCAPI_REPLICA_PATH` or `WCAPI_DATABASE_URL`. A wrong value breaks the deployment
  and there is no reason to change them.
- A web page for administration.

## Anti-goals

The tool has failed, even if it works, when any of these happen:

- The owner has to type a command or read a Python traceback to finish a job.
- A token value is shown, logged or stored anywhere after the one screen that creates it.
- The Turso credential is ever displayed.
- An action interrupts the API without first saying so and asking for confirmation.
- A failed action leaves a service stopped without the screen saying so.
- The permissions granted to `orthel` allow anything beyond the jobs listed above. The one
  known exception is the service-file path described under "Consequences the owner should
  know".

## Constraints (checked on the server, 2026-12-11)

- Ubuntu 26.04.1, systemd 259, polkit 127 (supports JavaScript rules in `/etc/polkit-1/rules.d`).
- `orthel` is in groups `api`, `systemd-journal`, `adm`, `sudo`, and has a password set, so
  password `sudo` still works after the passwordless rule is removed.
- `/opt/esi-api` is `api:api` mode 750. `orthel` reaches the checkout through the `api` group.
- `/etc/esi-api.env` and `/etc/wcapi-sync.env` are `root:root` mode 600. systemd reads them as
  root before starting the services, so the `api` user never needs read access.
- `wcapi.tokens.save` replaces the settings file by writing a temporary file beside it and
  renaming. That needs write access to the containing directory, and it calls `chown` back to
  the original owner, which only root can do.
- No API route answers without a token. `/api/freshness` returns 401 with no token.
- `wcapi-sync` pulls once at start, then logs `pull ok changed=<bool> in <n>s` every interval.
- The server has terminal definitions for `xterm-256color` and Alacritty, not Ghostty or Kitty.
- `uv sync` installs this project in editable mode, so a program started from the checkout's
  `.venv` runs the source files in the checkout.
- A non-root user cannot ask polkit in advance whether a specific unit action is allowed, and
  cannot read `/etc/polkit-1/rules.d`. A refusal is only seen when the action is tried.
- A new group membership applies to sessions opened after it is granted, not to open ones.
- Project: Python 3.12, uv, FastAPI. CI runs ruff, `ruff format --check`, pyright and pytest.
  No terminal UI library is installed yet.

## Approaches

**A. Tool on the server; permissions from groups, polkit and fixed systemd jobs (picked).**
The tool runs on the server as `orthel`. Each job gets the narrowest standard grant: group
membership for reading logs and writing settings, a polkit rule for starting and restarting
named services, and fixed one-shot systemd units for the steps that must run as `api` or
root. No custom code runs as root. Costs: several small pieces of server setup, and long jobs
report progress through the journal, not a pipe.

**B. Tool on the server; one root helper behind a narrow passwordless `sudo` rule.**
Simplest to build: the tool calls `sudo -n wcapi-adminctl <verb>` and reads its output. It was
not picked because it is still `sudo`, custom code runs as root, and that helper must validate
every argument correctly forever.

**C. Tool on the workstation, sending each action over SSH.**
Nothing new to open on the server. It was not picked because every action still needs the same
server permissions as A, and it adds a second program that must stay in step with the server.

Approach A is used. A one-word launcher on the workstation gives the convenience of C.

The owner handed these choices over ("proceed with all your recommendations"). Everything in
"Design" below is the designer's call unless marked **Owner**.

## Design

### Where it runs and how it opens

- The tool is a new console script, `wcapi-admin`, in this repository (`src/wcapi/admin/`),
  built with the Textual library. Textual becomes a normal dependency, so the server's existing
  install command (`uv sync --frozen --no-dev`) installs it and the update procedure does not
  change.
- On the server, `/usr/local/bin/wcapi-admin` points at the script in the checkout's `.venv`.
- On the workstation, a launcher named `wcapi-admin` in `~/.local/bin` opens an SSH session to
  `orthel@2.28.108.214` and starts the tool. It sets a terminal type the server knows
  (`xterm-256color`) and prints one plain sentence if the connection fails. The launcher is a
  plain script with no dependency on the tool, and works on Linux and macOS.
- **Rescue.** `wcapi-admin --rescue` on the workstation does not start the screen tool. It asks
  "Put back the previous version and restart?", then starts `wcapi-rollback` over SSH and
  prints whether both services are running. It exists for the case where an update leaves the
  tool itself unable to start.
- `wcapi-admin --demo` runs the full interface against simulated data on any machine. It is for
  trying the interface, for screenshots, and it is the backend the tests use.
- At start the tool checks what it can check: the settings directory is writable, the journal
  is readable, the checkout's git state is readable. If the account is in the `wcapi-admin`
  group but the open session predates that, the screen says "Disconnect and reconnect to finish
  setup". Anything else missing shows "Setup incomplete" naming the piece. The polkit grant
  cannot be checked in advance; a refusal at the first service action leads to the same "Setup
  incomplete" screen. The tool never lets `systemctl` prompt for a password inside the screen,
  and never shows a traceback.

### Permission model

One new group, `wcapi-admin`, with `orthel` as its member.

| Job | What it needs | How `orthel` gets it |
|---|---|---|
| Service state | nothing special | — |
| Logs | read the journal | group `systemd-journal` (already a member) |
| Run the tool, read the deployed version | read `/opt/esi-api/app` | group `api` (already a member); the checkout is marked safe for git system-wide |
| Restart `esi-api`, `wcapi-sync` | manage those two units | polkit rule for group `wcapi-admin`, limited to `start` and `restart` on named units |
| Check for a new version | run `git fetch` as `api` | one-shot unit `wcapi-fetch` (runs as `api`); the polkit rule lets the group start it |
| Update; put back the previous version | run git and uv as `api`, then install service files and restart as root | one-shot units `wcapi-update` and `wcapi-rollback` (run as `api`). When either succeeds, systemd itself starts `wcapi-apply` (runs as root). The polkit rule lets the group start `wcapi-update` and `wcapi-rollback` only |
| Tokens and settings | write the two settings files | the files move to a new directory `/etc/wcapi/` (`root:wcapi-admin`, setgid, mode 2770); files are mode 660 |

Details:

- **The server finishes an update on its own.** `wcapi-update` records the previous version,
  fast-forwards and installs packages. Its success triggers `wcapi-apply`, which copies every
  service file that exists in the checkout's `deploy/` directory into `/etc/systemd/system`,
  reloads systemd, and restarts `wcapi-sync` and `esi-api`. `wcapi-rollback` resets to the
  previous version, installs packages, and triggers the same `wcapi-apply`. The tool only
  starts the first unit and then watches. A dropped connection or a crashed tool cannot leave
  the update half done.
- `wcapi-apply` contains only fixed commands (`install`, `systemctl daemon-reload`,
  `systemctl restart`). It copies what exists, not a fixed list of names, so it still works
  after a rollback to a version with fewer service files.
- The one-shot units take no parameters. The previous version is stored as a git ref in the
  checkout (`refs/wcapi/previous`). Nothing the tool passes in can change what a unit runs.
- Every one-shot unit has a start timeout, so a hung `git fetch` or package install fails and
  can be retried. The polkit rule does not allow `stop`.
- The polkit rule names every unit and verb it allows. It does not allow `stop`, `enable`,
  `disable`, or any other unit.
- The settings files keep their names: `/etc/wcapi/esi-api.env` and `/etc/wcapi/wcapi-sync.env`.
  Both service files change their `EnvironmentFile=` lines to match.
  `wcapi.tokens.DEFAULT_ENV_FILE` changes too, so `wcapi-token` keeps working, now without
  `sudo` for group members.
- `wcapi.tokens.save` stops calling `chown` when it is not root. The setgid directory gives new
  files the `wcapi-admin` group.
- The line-preserving, write-then-rename edit in `wcapi.tokens` becomes a small shared helper
  that sets any `KEY=value` line. Tokens and settings both use it.
- **Settings backup.** Each settings file has one backup, `<name>.bak`. The backup is refreshed
  only from a state that passed the health check: after a successful save, the now-working file
  becomes the backup. A failed attempt never overwrites it.

Consequences the owner should know:

- Anyone who gets into the `orthel` account can do every job in this document without a
  password. Today that account can do anything as root without a password, so this is narrower.
- The `orthel` account can read `/etc/wcapi/*.env` directly: the token digests (not the tokens)
  and the Turso credential. The tool never displays the credential, but the file is readable.
- `wcapi-apply` installs service files from the checkout as root. A person who can both push to
  GitHub `main` and use the `orthel` account could get root that way. The `orthel` account
  alone cannot. This is the price of "Update reinstalls a changed service file itself"; without
  it, a service-file change is a manual `sudo` step.
- Removing `/etc/sudoers.d/90-orthel-nopasswd` is the owner's decision, after the tool is
  verified on the server. Password `sudo` remains for the non-goal jobs.

### Look and behaviour

- **Colors follow the terminal.** The tool uses the terminal's own palette, so it matches the
  workstation theme and changes with it. Green means running, yellow means working or starting,
  red means failed. One accent color marks the focused item.
- **Layout.** Title bar with the host name, a status panel, a menu, and a footer that always
  lists the keys that work on the current screen. Rounded borders, generous spacing. Content is
  centered with a maximum width near 100 columns and must work at 80×24.
- **Keys.** Up/Down or Tab to move, Enter to select, Esc to go back, `q` to quit. Mouse clicks
  work. There is no command entry anywhere.
- **Words.** Plain names first ("Data sync"), with the technical name in dim text beside it
  (`wcapi-sync`) for use when asking for help.
- **Confirmation.** Any action that restarts a service, deletes something, or changes the
  deployed version opens a dialog that states what will happen ("The API will be unavailable
  for about 2 seconds") with the safe choice focused.
- **Long jobs** show a list of steps, each with a spinner, then a check or a cross. Raw output
  is behind "Show details".
- **Errors** are one plain sentence, a "Details" section with the last log lines, and the next
  action as a button.
- **Health check.** It covers only the services the action restarted. For the API: the service
  is active and `http://127.0.0.1:8000/api/freshness` without a token returns 401. For the
  data sync: the service is active and logs `pull ok` after the restart. It fails on a timeout
  or on an error line from a restarted service.

### Screens

Home:

```
╭ wcapi admin ────────────────────── api.wintercomarkets.space ╮
│                                                              │
│  API         ● running   up 3h 12m                  esi-api  │
│  Data sync   ● running   last pull 2 min ago     wcapi-sync  │
│  Version     a81d251  fix: canonical fit doctrine names…     │
│              ✓ up to date · checked 1 min ago                │
│                                                              │
│  ▸ Update                                                    │
│    Restart                                                   │
│    API tokens                3 issued                        │
│    Logs                                                      │
│    Settings                                                  │
│                                                              │
│  ↑↓ move   Enter select   r refresh   q quit                 │
╰──────────────────────────────────────────────────────────────╯
```

- Service state refreshes on its own every few seconds. The version check runs when the tool
  opens and on `r`.
- A warning line appears above the menu when something needs attention:
  - "Data sync has not pulled successfully for 23 minutes" (more than three intervals).
  - "2 changes are ready to install".
  - "The last update did not finish" or "The last update failed", read from the state of the
    update units, with **Put back previous version** offered. This covers an update that was
    interrupted or that failed while the tool was closed.
  - "The services are still running the older version", when a service started before the last
    successful update finished, with **Restart** offered.

Update:

```
  Update                                    a81d251 → 4c2e9f0

  2 changes on GitHub
    • feat: MCP server at /mcp
    • fix: strip whitespace from sync token
  This update also changes a service file: esi-api.service

  [ Update now ]   [ Back ]

  ✓ Download the new version
  ✓ Install packages
  ◐ Install service files
  · Restart services
  · Check that the API answers                [ Show details ]
```

- "Check for a new version" starts `wcapi-fetch`, then compares the deployed commit with
  `origin/main` and lists the commit subjects in between.
- "Update now" starts `wcapi-update`. The step list follows the units' progress through their
  state and the journal. The tool loads everything it needs before starting the unit, because
  the update replaces the tool's own files while it runs.
- When the units finish, the tool runs the health check for both services.
- On a failed unit or a failed health check the screen shows the step, the last log lines, and
  **Put back previous version**, which starts `wcapi-rollback` and runs the health check again.
  The Home screen then shows the newer version as available.
- The update only fast-forwards. If the server checkout has local changes, the tool says so and
  stops; it never discards them.
- If the update changes a file in `deploy/` that `wcapi-apply` does not install (the Caddy
  configuration, the polkit rule, the setup script) or adds a service file the polkit rule does
  not name, the screen lists it under "Needs a one-time manual step". It does not block the
  update.
- After an update that changed the tool itself, the screen offers "Reopen wcapi admin".

Restart: three choices (API, Data sync, Both), a confirmation, then the health check result.

API tokens:

```
  API tokens                                        3 issued

  Name              Markets   Doctrines
  alice-frontend       ✓          ✓
  bob-sheets           ✓          –
  status-page          –          –     freshness only

  n New   Enter Change access   p Replace   x Revoke   Esc Back

  ╭ New token ───────────────────────────────────────────╮
  │ Name     alice-frontend                              │
  │ Access   [x] Markets     /api/market/*               │
  │          [x] Doctrines   /api/doctrines, /api/fits   │
  │          Neither box: /api/freshness only            │
  │                                                      │
  │ Creating a token restarts the API (about 2 seconds). │
  │                [ Create ]   [ Cancel ]               │
  ╰──────────────────────────────────────────────────────╯
```

- The access choices come from `wcapi.tokens.FEATURES`, so a new feature appears in the form
  without a change to the tool. Each choice shows the routes it unlocks.
- **New** writes the token, restarts the API, waits for it to answer, then shows the token once
  in a highlighted box with the line "This is shown once."
- **Getting the token out.** The box has a **Copy** button (clipboard through the terminal,
  which works over SSH only in terminals that allow it, and the tool cannot tell whether it
  worked). The token is also plain text on one line that can be selected by hand, with the
  terminal's own instruction shown beside it. The screen stays until the owner chooses "I have
  the token". If the token was not captured, **Replace** issues a new one.
- **Change access** edits the user's features in place and keeps the same token. This is a new
  function in `wcapi.tokens`; today it needs revoke and re-issue. The `wcapi-token` command
  gains the same ability.
- **Replace** is for a lost or leaked token: it issues a new token with the same name and
  access, and the old one stops working.
- **Revoke** asks for confirmation and names the user.
- One token per name, as today. Names are limited to letters, digits, `.`, `_` and `-`.
- Every change restarts the API once and reports the API health check.

Logs: choose a source (API, Data sync, Updates), a time range (last 15 minutes, last hour,
today), and an "Errors only" toggle. The view follows new lines until the owner scrolls up.

Settings:

```
  Settings

  Data sync
    Minutes between data pulls        [ 5 ]
    Turso database address            libsql://…turso.io      (shown only)
    Turso credential                  set                     [ Replace ]

  API
    Websites allowed to call the API from a browser
      (•) Any website
      ( ) Only these:  …

  [ Save ]   [ Back ]
```

- Save shows which service will restart, asks for confirmation, writes the file, restarts only
  the affected service, and runs that service's health check.
- The credential field is masked while typing and is never read back to the screen.
- If the health check fails after a save, the screen offers **Put back previous settings**,
  which restores the backup and restarts the service.
- Validation happens before anything is written: the interval is a number from 1 to 1440; each
  allowed website is an `https://` origin; the credential is not blank.

### Setup, first rollout and documentation

- A setup script in `deploy/`, safe to run more than once, performs the one-time root steps:
  create the group and add `orthel`, create `/etc/wcapi/` and move the two settings files,
  install the service files and the polkit rule, mark the checkout safe for git, create
  `/usr/local/bin/wcapi-admin`, and restart the services. It ends by saying "Disconnect and
  reconnect" because the new group applies to new sessions only.
- The script has an undo mode that puts the settings files and the previous service files back
  and restarts the services.
- **First rollout order.** Once this work is on `main`, the service files in `deploy/` point at
  `/etc/wcapi/`, so the old update instructions would stop both services. The first rollout is
  therefore done by the setup script alone: it pulls, installs packages, then performs the
  steps above. `deploy/README.md` says so at the top of "Updating".
- The setup script and the new units are rehearsed on a disposable Ubuntu 26.04 machine (a
  local virtual machine or container) before they run on the production server.
- The workstation launcher is installed into `~/.local/bin`.
- `README.md` and `deploy/README.md` are rewritten around the tool. The command-line procedures
  move to a short "Without the tool" section.

### Testing

- The tool talks to the server through one small interface (service state, start a unit and
  watch it, read the journal, read and write a settings file, read the git state). A simulated
  implementation backs `--demo` and the tests; no test needs systemd, polkit or a network.
- Automated: the settings-file helper and token functions (existing test style), and each
  screen's flows through Textual's test driver against the simulated server, including the
  failure paths (failed update, interrupted update, failed health check, missing permission,
  session that predates the group).
- CI also checks the service files in `deploy/` with `systemd-analyze verify`.
- Rehearsal on the disposable machine: setup, undo, update, a deliberately broken update
  followed by put-back, and `--rescue`.
- Manual, on the production server, once after setup: a written checklist that walks every job
  as `orthel` in a fresh session with the passwordless `sudo` rule temporarily disabled.

## Left to the builder

- File layout inside `src/wcapi/admin/`, widget structure, refresh intervals, exact wording.
- Hardening options and timeout values on the new one-shot units, how `wcapi-update` and
  `wcapi-rollback` trigger `wcapi-apply`, and the exact polkit rule text.
- How journal lines are read (for example `journalctl` JSON output) and how "Reopen" restarts
  the tool.
- Whether the terminal-palette mode in the installed Textual version supports everything the
  screens need; if it does not, pick the closest built-in theme and say so.
- How hand selection of the token works in the installed Textual version (built-in text
  selection, or a modifier key the screen names).
- Which disposable machine to rehearse on.
- Timeouts for the health check.

## Changes after the builder check

A reviewer read the approved design as a builder would. These changes came from that review.
All are the designer's calls.

1. The server now finishes an update itself (`wcapi-apply` is triggered by systemd), and the
   tool only watches. Before, the tool ran each step, so a dropped connection could leave new
   code on disk with old code running.
2. Home reports an interrupted or failed update and services still running the older version.
3. A `--rescue` option on the workstation launcher puts back the previous version without the
   screen tool, for an update that breaks the tool itself.
4. Every one-shot unit has a timeout.
5. `wcapi-apply` copies the service files that exist, not a fixed list.
6. The startup check no longer claims to verify the polkit grant, and it tells a session that
   predates the group to reconnect.
7. The health check covers only the restarted service. Before, a token change would have
   waited up to one sync interval for a data pull that was never going to happen.
8. The settings backup is refreshed only from a working state.
9. The token screen has a second way to get the token out and stays until confirmed.
10. Setup has an undo mode, a defined first-rollout order, and a rehearsal on a disposable
    machine before production.
11. **Scope reduction:** changing the Turso database address is removed (now a non-goal). The
    owner's approved scope named the credential, not the address; a different database needs
    the local copy rebuilt.
