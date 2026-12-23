# Rehearsal of the wcapi-admin rollout on a disposable container

This rehearses `deploy/wcapi-setup.sh` and the tool on a local container that looks like the API
server before setup. It never connects to the production server, and nothing here is for a real
server.

## Files

- `Containerfile`: Ubuntu 26.04 with systemd, dbus, polkitd, git, sudo, curl and uv (installed as
  in `docs/deployment.md` "First deploy" step 2). Its command is `/sbin/init`.
- `prepare.sh`: run inside the container as root. It builds the server as it is before setup:
  "First deploy" steps 1, 4, 5 and 6 as they are on `main` before the wcapi-admin branch, with
  these changes:
  - "GitHub" is the bare repository `/srv/wcapi.git`, made from `/src` with `main` at the commit
    before the branch (`git merge-base main HEAD`, or `WCAPI_REHEARSAL_BASE`). The `api` account
    gets a git `safe.directory` entry for it, because it is owned by root.
  - `/etc/esi-api.env` and `/etc/wcapi-sync.env` are `root:root` 600, with
    `WCAPI_TURSO_URL=libsql://rehearsal.invalid` and a dummy credential.
  - The replica is built with `tests/conftest.py`'s `build_replica` into
    `/opt/esi-api/data/wcmktnewkeep.db`.
  - The account `testadmin` (password `rehearsal`, no passwordless sudo) is in the groups `api`,
    `systemd-journal` and `sudo`.

The data sync cannot reach Turso here, so every check that needs a successful pull fails. That
failure is expected. Every other check must pass.

## Commands

Run these on the workstation, from the repository root:

```bash
podman build -t wcapi-rehearsal deploy/rehearsal
podman run -d --name wcapi-rehearsal --systemd=always --cap-add=SYS_ADMIN -v "$PWD":/src:ro wcapi-rehearsal
podman exec wcapi-rehearsal /src/deploy/rehearsal/prepare.sh
```

`--cap-add=SYS_ADMIN` is needed with rootless podman. Without it, systemd cannot set up the
services' sandboxing and both services fail with `status=217/USER`.

Test commits are made in a scratch clone inside the container, so they never reach the branch:

```bash
podman exec -it wcapi-rehearsal bash
git config --global user.name Rehearsal; git config --global user.email rehearsal@invalid
git clone /srv/wcapi.git /root/work    # edit, commit, then: git -C /root/work push origin main
```

Open the tool in a new login session for `testadmin`. `podman exec --user testadmin` is not a login
session with the new group, so use `su -`:

```bash
tmux new-session -d -s rehearsal -x 100 -y 30 \
  'podman exec -it wcapi-rehearsal su - testadmin -c "cd / && wcapi-admin"'
tmux send-keys -t rehearsal Down Enter      # drive it
tmux capture-pane -p -t rehearsal           # read it (-e shows which button has focus)
```

Killing that tmux session is the dropped connection in step 6. Killing the `podman exec` client
does not end the processes inside the container, as an SSH disconnect would. So after the kill,
send them the hang-up that sshd would send: `pkill -HUP -u testadmin -f bin/wcapi-admin`.

When done: `podman rm -f wcapi-rehearsal` and `tmux kill-session -t rehearsal`.

## Checklist and results

The commands below use the current example account and launcher settings. The recorded results predate those changes.

Rehearsed on 2026-12-12 at feat/admin-tui cc4acf5 plus fix 3a6a542, base main 94ee7f4. The
container had systemd 259 (259.9-0ubuntu0.1), polkitd 127, dash 0.5.12, uv 0.13.15 and podman 6.2.1
(rootless, crun, cgroups v2).

1. **Build and prepare.** Expect `systemctl is-active esi-api` → `active` and
   `curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/api/freshness` → `401`.
   - Result: PASS. The `--cap-add=SYS_ADMIN` and `safe.directory` changes above came out of this
     step.
2. **Setup.** Run `git -C /src push /srv/wcapi.git HEAD:main` in the container. Then run
   `sudo -u api -H git -C /opt/esi-api/app pull` and, as root,
   `/opt/esi-api/app/deploy/wcapi-setup.sh --user testadmin`. Expect the last line
   `Setup is complete. …`, both services `active`, `/etc/wcapi` mode `2770 root:wcapi-admin` and
   `/etc/esi-api.env` gone.
   - Result: PASS. Setup took 4 s.
3. **Permissions, as `testadmin` in `su - testadmin`.** `systemctl --no-ask-password restart
   esi-api.service` → exit 0; `stop esi-api.service`, `start wcapi-apply.service`,
   `restart ssh.service` → refused; `git -C /opt/esi-api/app rev-parse HEAD` → a commit;
   `wcapi-token list` → prints, with no `sudo`.
   - Result: PASS. The refusal reads `Access denied as the requested operation requires
     interactive authentication…`, which the tool recognises. `wcapi-token` is not on testadmin's
     PATH: use `/opt/esi-api/app/.venv/bin/wcapi-token list`, as the docs do. It printed
     `No tokens.`.
4. **The tool.** Home shows both services and the version. Then try Restart → API; API tokens →
   New, Change access, Replace, Revoke; Logs → each source; Settings → change the interval and
   save, then Put back previous settings, and check that the file is restored.
   - Result: PASS. The data-sync health checks (Restart → Data sync, Settings save, put-back) fail
     as expected. After each save the settings file is `660 testadmin:wcapi-admin`. The put-back
     restored the file byte for byte.
5. **Update.** Push a commit that changes only a comment in `deploy/esi-api.service` and one in
   `src/wcapi/api/main.py`. Expect Home `1 change is ready to install`; Update lists the change
   and the service file; Update now completes steps 1–4; `/etc/systemd/system/esi-api.service`
   has the new comment.
   - Result: FAILED on the first run. The update finished in systemd, but the screen stayed on
     "Install packages": systemd 259 unloads a finished one-shot that no loaded unit refers to,
     and its end time goes with it. Fixed in 3a6a542 (`esi-api.service` now has
     `Before=wcapi-update.service wcapi-rollback.service`). After the fix: PASS. Only the
     data-sync part of step 5 failed, as expected.
6. **Dropped connection.** Push another commit, press Update now and kill the session during
   "Install packages". After 60 s, reopen: the new version is deployed and both services run.
   - Result: PASS. A plain package change installs in about 1 s, too fast to interrupt. So the
     test commit added a local package whose build backend sleeps 45 s.
7. **Broken update and put-back.** Push a commit that makes `wcapi.api.main` raise at import.
   Expect Update → step 5 fails → Put back previous version → the API answers 401 again, and
   Home shows `1 change is ready to install`.
   - Result: PASS. Also checked: an update that fails in `uv sync` marks "Install packages"
     failed, and `wcapi-update` keeps `Result=exit-code` and its end time.
8. **Rescue.** Push a commit that makes `wcapi.admin.app` raise at import and update to it. Then
   set `WCAPI_ADMIN_HOST=testadmin@localhost` for the fake SSH client and run the launcher's `--rescue`. Expect both services `active` and the tool starting again.
   - Result: PASS. The launcher ran in the container under `dash`, with a stand-in `ssh` first on
     PATH that runs the command through `su - testadmin -c`. Answer `n` → `Nothing was changed.`
     Answer `y` → `Done. The API and the data sync are running.` in 2 s.
9. **Undo.** Run `wcapi-setup.sh --undo` as root. Expect `/etc/esi-api.env` and
   `/etc/wcapi-sync.env` back as `root:root` 600, the old service files, both services `active`,
   and testadmin's restart refused. Then run setup once more.
   - Result: PASS. The `.bak` files stay in `/etc/wcapi`, and undo prints the command that
     deletes them. The second setup run worked.
10. **Record**, remove the container and run the checks.
    - Result: done. Inside the container, Ubuntu 26.04 mixes GNU `mv`, `cp` and `rm` with uutils
      `install`, `chown`, `chmod`, `stat`, `readlink` and `ln`. Each behaves as the setup script
      expects. `dash -n` passes on the launcher. `shellcheck` reports only SC2016 (info) on the
      launcher's rescue command, which the server expands on purpose.
