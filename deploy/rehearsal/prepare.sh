#!/usr/bin/env bash
# Run as root inside the rehearsal container (see README.md here). Builds the API server as it is
# before wcapi-admin setup: docs/deployment.md "First deploy" steps 1, 4, 5 and 6 as they are on
# main before the wcapi-admin branch, with "GitHub" replaced by the bare repository /srv/wcapi.git.
# Never run this on a real server.
set -euo pipefail

SRC=/src
APP=/opt/esi-api/app
REMOTE=/srv/wcapi.git
REPLICA=/opt/esi-api/data/wcmktnewkeep.db
# The commit before the branch's first commit; override with WCAPI_REHEARSAL_BASE.
BASE=${WCAPI_REHEARSAL_BASE:-$(git -C "$SRC" merge-base main HEAD)}

[[ $(id -u) == 0 ]] || { echo "Run this as root inside the rehearsal container." >&2; exit 1; }
[[ -f /run/.containerenv ]] || { echo "This is not a container; stopping." >&2; exit 1; }
[[ ! -e /opt/esi-api ]] || { echo "/opt/esi-api exists already; use a fresh container." >&2; exit 1; }
cd /

echo "== The local 'GitHub': $REMOTE with main at $BASE"
git init --quiet --bare --initial-branch=main "$REMOTE"
git -C "$SRC" push --quiet "$REMOTE" "$BASE:refs/heads/main"

echo "== Step 1: service user and directories"
useradd --system --create-home --home-dir /opt/esi-api --shell /usr/sbin/nologin api
install -d -o api -g api -m 750 /opt/esi-api/data

echo "== Step 4: code and virtualenv"
# Stand-in for GitHub: the root-owned bare repository needs a git exception for api. Production
# fetches over SSH and needs no such entry.
sudo -u api -H git config --global --add safe.directory "$REMOTE"
sudo -u api -H git clone --quiet "$REMOTE" "$APP"
sudo -u api -H env UV_PYTHON_INSTALL_DIR=/opt/esi-api/python UV_PYTHON_PREFERENCE=only-managed \
    uv sync --quiet --directory "$APP" --frozen --no-dev --compile-bytecode

echo "== Step 5: settings (root:root 600 in /etc)"
install -m 600 -o root -g root "$APP/deploy/esi-api.env.example" /etc/esi-api.env
install -m 600 -o root -g root "$APP/deploy/wcapi-sync.env.example" /etc/wcapi-sync.env
sed -i -e 's|^WCAPI_TURSO_URL=.*|WCAPI_TURSO_URL=libsql://rehearsal.invalid|' \
    -e 's|^WCAPI_TURSO_AUTH_TOKEN=.*|WCAPI_TURSO_AUTH_TOKEN=rehearsal-dummy-credential|' \
    /etc/wcapi-sync.env

echo "== The replica: tests/conftest.py build_replica into $REPLICA"
# conftest.py imports pytest, which the server's venv lacks, so only its two helpers are loaded.
sudo -u api -H "$APP/.venv/bin/python" - "$APP/tests/conftest.py" "$REPLICA" <<'PY'
import ast
import sqlite3
import sys
from collections.abc import Iterator
from pathlib import Path

import turso

source = Path(sys.argv[1])
tree = ast.parse(source.read_text())
wanted = [n for n in tree.body if isinstance(n, ast.FunctionDef)
          and n.name in ("split_sql", "build_replica")]
names = {"sqlite3": sqlite3, "turso": turso, "Iterator": Iterator, "Path": Path,
         "FIXTURES": source.parent / "fixtures"}
exec(compile(ast.Module(body=wanted, type_ignores=[]), str(source), "exec"), names)
names["build_replica"](Path(sys.argv[2]))
PY

echo "== Step 6: sync first, then the API"
install -m 644 -t /etc/systemd/system "$APP/deploy/wcapi-sync.service" "$APP/deploy/esi-api.service"
systemctl daemon-reload
systemctl enable --quiet --now wcapi-sync
systemctl enable --quiet --now esi-api

echo "== Rehearsal account: testadmin (password sudo only)"
useradd --create-home --shell /bin/bash --groups api,systemd-journal,sudo testadmin
echo 'testadmin:rehearsal' | chpasswd

code=000
for _ in $(seq 30); do
    code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/api/freshness || true)
    [[ $code == 000 ]] || break
    sleep 1
done
echo "esi-api: $(systemctl is-active esi-api)  wcapi-sync: $(systemctl is-active wcapi-sync)"
echo "GET /api/freshness without a token: $code"
