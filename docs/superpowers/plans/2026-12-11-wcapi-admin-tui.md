# wcapi admin Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build `wcapi-admin`, a Textual screen-based tool that lets the `orthel` account do every routine job on the production API server with no `sudo` and no typed commands.

**Architecture:** The tool runs on the server as `orthel` and talks to the machine through one small interface, `Server` (`src/wcapi/admin/backend.py`). `RealServer` implements it with `systemctl`, `journalctl`, `git` and file access; `SimServer` implements it in memory for `--demo` and for every test. All decisions (health check, update progress, Home notices, settings validation) are plain functions over that interface; the Textual screens only display them. Server permissions come from one group (`wcapi-admin`), one polkit rule, and four fixed one-shot systemd units; no custom code runs as root.

**Tech Stack:** Python 3.12, uv, Textual 8.2 (`ansi-dark` theme: the terminal's own palette), pytest + pytest-asyncio (`asyncio_mode = "auto"`), systemd, polkit, POSIX sh / bash for the two scripts.

**Spec:** `docs/superpowers/specs/2026-12-11-wcapi-admin-tui-design.md`. Read it first; this plan does not repeat its screen mock-ups or wording.

## Global Constraints

- Branch `feat/admin-tui`. Commit locally after each task. Do not push, open a PR, or touch the production server (`2.28.108.214`); those need the owner's go-ahead.
- Every task ends with `uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest -q` passing. Line length 100. Ruff rules `E, F, I, UP, B, ASYNC`. Pyright `standard`.
- No test may need systemd, polkit, a network, or root. Screen tests use `SimServer` and Textual's `App.run_test()`.
- Dependency: `textual>=8.2,<9` in `[project] dependencies` (not the dev group), so `uv sync --frozen --no-dev` installs it on the server.
- A token value exists only in the return value of `tokens.add` / `tokens.replace` and on the one reveal screen. Never log it, store it, or put it in an exception message.
- The Turso credential (`WCAPI_TURSO_AUTH_TOKEN`) is never read back to the screen, a log, or an exception message. The field shows only `set` or `not set`.
- The owner never sees a Python traceback and never gets a password prompt: every `systemctl` call that changes state passes `--no-ask-password`.
- Any action that restarts a service, deletes something, or changes the deployed version opens `ConfirmDialog` first, with the safe button focused.
- Screens work at 80×24. Content is centered with `max-width: 100`.
- Plain name first, technical name dim beside it: "API" (`esi-api`), "Data sync" (`wcapi-sync`).
- Fixed names: units `esi-api.service`, `wcapi-sync.service`, `wcapi-fetch.service`, `wcapi-update.service`, `wcapi-rollback.service`, `wcapi-apply.service`; group `wcapi-admin`; settings directory `/etc/wcapi/` holding `esi-api.env` and `wcapi-sync.env`; checkout `/opt/esi-api/app`; git ref `refs/wcapi/previous`.
- All log text, commit subjects and token names are untrusted text. Display them with `markup=False` or `rich.text.Text(...)`, never as Rich markup.

## Decisions this plan adds to the spec

1. **Backup refresh covers token changes.** Restoring a settings backup restores the whole file, including the token line. So every change that passes its health check refreshes the backup, token changes included. Otherwise "Put back previous settings" could bring a revoked token back.
2. **Home shows "An update is in progress"** when an update unit is still running as the tool opens (the dropped-connection case), and opens the Update screen in watching mode.
3. **Token names** are 1–64 characters from letters, digits, `.`, `_`, `-`.
4. **"Errors only"** means journal priority ≤ 3, or a message containing `ERROR`, `CRITICAL` or a Python traceback header. The Python services log errors at journal priority 6, so priority alone would hide them.
5. **Feature help text** lives in `wcapi.tokens.FEATURE_HELP` and names the MCP tools as well as the REST routes (PR #9 added `/mcp`).
6. **A consequence the spec omits:** `wcapi-apply` installs service files from a directory the `api` account owns, so the `api` account could also become root at the next update. The two running services cannot write there (`ProtectSystem=strict`). `deploy/README.md` states this next to the spec's other consequences.

## Review Focus

Inputs the spec implies but does not spell out. Each has a test in the named task.

1. **A settings file that is not in the example's shape** (key missing, key only present as a `#KEY=` comment, no trailing newline, a quoted value): a save must change one line, never duplicate a key, and keep every other byte. → Task 1.
2. **Text containing Rich markup characters** (`[/]`, `[bold]`) in a log line, a commit subject or a token name: the screen must show it literally, not crash. → Tasks 9, 10, 11.
3. **The settings file changes between opening a screen and pressing Save** (a second session, or `wcapi-token` in another terminal): Save must re-read the file and change only its own keys, so a token issued meanwhile survives. → Task 6.
4. **Bad token names** (blank, spaces, 65 characters, a name that already has a token): the form shows one sentence and nothing is written or restarted. → Tasks 2, 9.
5. **A terminal smaller than 80×24** (60×15): the tool stays usable or says "Make this window larger", and does not crash. → Task 7.

---

## File structure

| File | Responsibility |
|---|---|
| `src/wcapi/envfile.py` (new) | Read a `KEY=value` settings file, set one key, write-then-rename, one `.bak` backup |
| `src/wcapi/tokens.py` (modify) | Uses `envfile`; new `set_features`, `replace`, name validation, `FEATURE_HELP`, new default path |
| `src/wcapi/admin/backend.py` (new) | `Server` protocol, data classes, unit-name constants, `is_error` |
| `src/wcapi/admin/sim.py` (new) | `SimServer`, `Scenario`, `SCENARIOS` |
| `src/wcapi/admin/health.py` (new) | Health checks; `apply_and_check`, `put_back` |
| `src/wcapi/admin/updates.py` (new) | Update progress, Home notices, manual-step detection |
| `src/wcapi/admin/settings.py` (new) | Settings view, validation, changes |
| `src/wcapi/admin/real.py` (new) | `RealServer` and its output parsers |
| `src/wcapi/admin/app.py` (new) | `AdminApp`, `main`, `run`, `preload`, crash report |
| `src/wcapi/admin/widgets.py` (new) | `ConfirmDialog`, `StepList`, `ResultPanel` |
| `src/wcapi/admin/screens/{home,restart,tokens,update,logs,settings,setup}.py` (new) | One screen each |
| `src/wcapi/admin/admin.tcss` (new) | All styling |
| `deploy/wcapi-{fetch,update,rollback,apply}.service`, `deploy/48-wcapi-admin.rules` (new) | Permissions |
| `deploy/wcapi-setup.sh`, `deploy/wcapi-admin-launcher.sh`, `deploy/verify-units.sh` (new) | Setup/undo, workstation launcher, CI check |
| `deploy/rehearsal/` (new) | Container recipe and checklist for the rehearsal |
| `tests/admin_util.py`, `tests/test_envfile.py`, `tests/test_admin_*.py`, `tests/test_deploy.py` (new) | Tests |

---

### Task 1: Shared settings-file helper

**Files:**
- Create: `src/wcapi/envfile.py`, `tests/test_envfile.py`
- Modify: `src/wcapi/tokens.py` (`save` only)

**Interfaces:**
- Produces:
  - `read_lines(path: Path) -> list[str]`
  - `get_value(lines: list[str], key: str) -> str | None` — value of the last `KEY=` line, surrounding single or double quotes removed; `None` if no such line. A `#KEY=` comment does not count.
  - `set_value(lines: list[str], key: str, value: str) -> list[str]` — new list; replaces every `KEY=` line with one `KEY=value` line at the first one's position, else appends.
  - `write_lines(path: Path, lines: list[str]) -> None` — temporary file beside `path`, same mode, `chown` to the original owner only when `os.geteuid() == 0`, then `os.replace`. Ends the file with one `\n`.
  - `backup_path(path: Path) -> Path` — `path.with_name(path.name + ".bak")`
  - `ensure_backup(path)`, `refresh_backup(path)`, `restore_backup(path)` — copy with `shutil.copyfile` then `chmod` to the source's mode. `ensure_backup` does nothing if the backup exists. `restore_backup` raises `FileNotFoundError` if it does not.

- [ ] **Step 1: Write the failing tests** in `tests/test_envfile.py`

```python
from pathlib import Path

import pytest

from wcapi import envfile

TEXT = '# comment kept\nWCAPI_A=1\n#WCAPI_B=5\nWCAPI_C=["*"]\n'


@pytest.fixture
def env(tmp_path: Path) -> Path:
    path = tmp_path / "x.env"
    path.write_text(TEXT)
    path.chmod(0o660)
    return path


def test_set_value_replaces_one_line_and_keeps_the_rest(env: Path):
    lines = envfile.set_value(envfile.read_lines(env), "WCAPI_A", "2")
    assert lines == ["# comment kept", "WCAPI_A=2", "#WCAPI_B=5", 'WCAPI_C=["*"]']


def test_set_value_appends_when_key_is_only_a_comment(env: Path):
    lines = envfile.set_value(envfile.read_lines(env), "WCAPI_B", "9")
    assert lines[2] == "#WCAPI_B=5" and lines[-1] == "WCAPI_B=9"
    assert envfile.get_value(lines, "WCAPI_B") == "9"


def test_set_value_collapses_a_duplicated_key():
    assert envfile.set_value(["K=1", "X=0", "K=2"], "K", "3") == ["K=3", "X=0"]


def test_get_value_strips_quotes_and_ignores_comments():
    assert envfile.get_value(["K='v'"], "K") == "v"
    assert envfile.get_value(['K="v"'], "K") == "v"
    assert envfile.get_value(["#K=v"], "K") is None


def test_write_lines_keeps_mode_and_adds_one_trailing_newline(env: Path):
    env.write_text("WCAPI_A=1")  # no trailing newline
    envfile.write_lines(env, envfile.set_value(envfile.read_lines(env), "WCAPI_A", "2"))
    assert env.read_text() == "WCAPI_A=2\n"
    assert env.stat().st_mode & 0o777 == 0o660
    assert [p.name for p in env.parent.iterdir()] == ["x.env"]  # no temporary file left


def test_write_lines_does_not_chown_when_not_root(env: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("os.chown", lambda *a: pytest.fail("chown called"))
    monkeypatch.setattr("os.geteuid", lambda: 1000)
    envfile.write_lines(env, ["K=1"])


def test_backup_is_created_once_refreshed_and_restored(env: Path):
    envfile.ensure_backup(env)
    env.write_text("WCAPI_A=2\n")
    envfile.ensure_backup(env)  # must not overwrite
    assert envfile.backup_path(env).read_text() == TEXT
    assert envfile.backup_path(env).stat().st_mode & 0o777 == 0o660
    envfile.restore_backup(env)
    assert env.read_text() == TEXT
    env.write_text("WCAPI_A=3\n")
    envfile.refresh_backup(env)
    assert envfile.backup_path(env).read_text() == "WCAPI_A=3\n"
```

- [ ] **Step 2: Run** `uv run pytest -q tests/test_envfile.py` — expect `ModuleNotFoundError: wcapi.envfile`.
- [ ] **Step 3: Implement `src/wcapi/envfile.py`** with the signatures above. Move the write-then-rename body out of `tokens.save`.
- [ ] **Step 4: Change `tokens.save`** to build the JSON value, then `envfile.write_lines(path, envfile.set_value(lines, "WCAPI_API_TOKENS", value))`. `tokens.load` keeps its error handling but reads through `envfile.read_lines` / `envfile.get_value`.
- [ ] **Step 5: Run** `uv run pytest -q tests/test_envfile.py tests/test_tokens.py` — all pass (the existing token tests prove `save` still keeps other lines and the mode).
- [ ] **Step 6: Commit** — `refactor: shared settings-file helper for tokens and settings`

### Task 2: Token changes in place, replace, and the new default path

**Files:**
- Modify: `src/wcapi/tokens.py`, `tests/test_tokens.py`

**Interfaces:**
- Consumes: `envfile` (Task 1).
- Produces:
  - `DEFAULT_ENV_FILE = Path("/etc/wcapi/esi-api.env")`
  - `FEATURE_HELP: dict[str, str] = {"MARKETS": "/api/market/* and the MCP market tools", "DOCTRINES": "/api/doctrines, /api/fits and the MCP doctrine tools"}`
  - `validate_username(username: str) -> None` — raises `TokenError("Use 1 to 64 letters, digits, dots, underscores or hyphens for the name.")` unless it fully matches `[A-Za-z0-9._-]{1,64}`. `add` calls it first.
  - `set_features(path: Path, username: str, features: list[str]) -> None` — same digest key, new features. `TokenError(f"No token for {username!r}.")` if absent; unknown-feature error as in `add`.
  - `replace(path: Path, username: str) -> str` — removes the user's entry, adds a new digest with the same features, returns the new token.
  - `users(path: Path) -> list[ApiUser]` — sorted by username.
  - CLI: `wcapi-token set-features USERNAME [FEATURE...]` and `wcapi-token replace USERNAME`.
  - Messages: `PermissionError` → `"Can't write {path}. Your account needs the wcapi-admin group."`; the closing line for the default path → `"Now restart the API: open wcapi-admin and choose Restart, or run: systemctl restart esi-api"`.

- [ ] **Step 1: Write the failing tests** (append to `tests/test_tokens.py`)

```python
def test_default_env_file_is_in_the_settings_directory():
    assert tokens.DEFAULT_ENV_FILE == Path("/etc/wcapi/esi-api.env")


def test_set_features_keeps_the_same_token(env_file: Path):
    token = tokens.add(env_file, "carol", ["MARKETS"])
    tokens.set_features(env_file, "carol", ["DOCTRINES"])
    assert token_line(env_file) == {
        hash_token(token): {"username": "carol", "features": ["DOCTRINES"]}
    }


def test_set_features_rejects_unknown_user_and_feature(env_file: Path):
    tokens.add(env_file, "carol", [])
    with pytest.raises(tokens.TokenError, match="No token for 'dave'"):
        tokens.set_features(env_file, "dave", [])
    with pytest.raises(tokens.TokenError, match="Unknown feature KILLS"):
        tokens.set_features(env_file, "carol", ["KILLS"])


def test_replace_issues_a_new_token_with_the_same_access(env_file: Path):
    old = tokens.add(env_file, "carol", ["MARKETS", "DOCTRINES"])
    new = tokens.replace(env_file, "carol")
    assert new != old
    assert token_line(env_file) == {
        hash_token(new): {"username": "carol", "features": ["DOCTRINES", "MARKETS"]}
    }


@pytest.mark.parametrize("name", ["", "has space", "a" * 65, "semi;colon", "ünïcode"])
def test_add_rejects_bad_names_and_writes_nothing(env_file: Path, name: str):
    before = env_file.read_text()
    with pytest.raises(tokens.TokenError, match="1 to 64 letters"):
        tokens.add(env_file, name, [])
    assert env_file.read_text() == before


def test_cli_set_features_and_replace(env_file: Path, capsys: pytest.CaptureFixture[str]):
    run(env_file, "add", "carol", "MARKETS")
    capsys.readouterr()
    assert run(env_file, "set-features", "carol", "DOCTRINES") == 0
    assert run(env_file, "replace", "carol") == 0
    out = capsys.readouterr().out
    assert hash_token(printed_token(out)) in token_line(env_file)
    assert token_line(env_file)[hash_token(printed_token(out))]["features"] == ["DOCTRINES"]


def test_every_feature_has_help_text():
    assert set(tokens.FEATURE_HELP) == set(tokens.FEATURES)
```

- [ ] **Step 2: Run** `uv run pytest -q tests/test_tokens.py` — the new tests fail with `AttributeError`.
- [ ] **Step 3: Implement** the items under "Produces". Update the module docstring's default path. If an existing test asserts the old "Run with sudo" or "sudo systemctl restart" wording, change that assertion to the new message.
- [ ] **Step 4: Run** `uv run pytest -q tests/test_tokens.py` — all pass.
- [ ] **Step 5: Commit** — `feat: change token access in place, replace a token, settings in /etc/wcapi`

### Task 3: The `Server` interface and the simulated server

**Files:**
- Create: `src/wcapi/admin/__init__.py` (docstring only), `src/wcapi/admin/backend.py`, `src/wcapi/admin/sim.py`, `tests/test_admin_sim.py`, `tests/admin_util.py`

**Interfaces:**
- Produces, in `backend.py`:

```python
API_UNIT, SYNC_UNIT = "esi-api.service", "wcapi-sync.service"
FETCH_UNIT, UPDATE_UNIT = "wcapi-fetch.service", "wcapi-update.service"
ROLLBACK_UNIT, APPLY_UNIT = "wcapi-rollback.service", "wcapi-apply.service"
PLAIN_NAMES = {API_UNIT: "API", SYNC_UNIT: "Data sync"}

class NotPermitted(Exception): ...          # polkit refused a start or restart
class ServerError(Exception):               # any other failed command
    def __init__(self, summary: str, details: str = ""): ...

@dataclass(frozen=True)
class UnitState:
    active_state: str                # active | inactive | activating | deactivating | failed
    result: str                      # "success" or systemd's failure word
    active_since: datetime | None    # ActiveEnterTimestamp
    finished_at: datetime | None     # InactiveEnterTimestamp

@dataclass(frozen=True)
class Commit:
    sha: str                         # 40 characters
    subject: str
    @property
    def short(self) -> str: ...      # first 7 characters

@dataclass(frozen=True)
class GitState:
    head: Commit
    remote: Commit | None                        # origin/main as of the last fetch
    pending: tuple[Commit, ...]                  # HEAD..origin/main, oldest first
    changed_paths: tuple[tuple[str, str], ...]   # (status letter, path) between HEAD and origin/main
    dirty: bool                                  # tracked files have local changes
    fetched_at: datetime | None
    has_previous: bool                           # refs/wcapi/previous exists and differs from HEAD

@dataclass(frozen=True)
class LogLine:
    at: datetime
    unit: str
    message: str
    priority: int                    # syslog priority, 6 when unknown
    cursor: str

@dataclass(frozen=True)
class Preflight:
    settings_writable: bool
    journal_readable: bool
    git_readable: bool
    in_group: bool                   # the account is a member of wcapi-admin
    session_has_group: bool          # this session's groups include it
    @property
    def problem(self) -> str | None: ...

def is_error(line: LogLine) -> bool: ...

class Server(Protocol):
    host: str
    api_env: Path
    sync_env: Path
    def now(self) -> datetime: ...                       # timezone-aware UTC, whole seconds
    async def sleep(self, seconds: float) -> None: ...
    async def preflight(self) -> Preflight: ...
    async def unit(self, name: str) -> UnitState: ...
    async def start(self, unit: str) -> None: ...        # returns once the job is queued
    async def restart(self, units: Sequence[str]) -> None: ...  # returns when systemd has restarted them
    async def journal(self, units: Sequence[str], *, since: datetime | None = None,
                      after: str | None = None, limit: int = 500) -> list[LogLine]: ...
    async def last_line(self, unit: str, text: str) -> LogLine | None: ...
    async def git(self) -> GitState: ...
    async def api_status(self) -> int | None: ...        # HTTP status of /api/freshness with no token
```

  `Preflight.problem` returns, in this order: `"Disconnect and reconnect to finish setup."` when `in_group and not session_has_group`; `"Setup incomplete: this account is not in the wcapi-admin group."` when `not in_group`; `"Setup incomplete: the settings directory /etc/wcapi is not writable."`; `"Setup incomplete: the service logs are not readable."`; `"Setup incomplete: the installed version in /opt/esi-api/app is not readable."`; else `None`.

  `is_error`: `line.priority <= 3` or the message matches `\b(ERROR|CRITICAL)\b|Traceback \(most recent call last\)`.

- Produces, in `sim.py`:

```python
@dataclass
class Scenario:
    pending: int = 2                     # commits waiting on GitHub (0, 1 or 2)
    service_file_change: bool = True     # the pending commits modify deploy/esi-api.service
    fail_step: Literal[None, "download", "packages", "apply"] = None
    api_down_after_update: bool = False  # the API never answers while the new version is deployed
    api_down_after_env_change: bool = False  # ... while api_env differs from its backup
    not_permitted: bool = False          # start() and restart() raise NotPermitted
    stale_session: bool = False
    missing: Literal[None, "settings", "journal", "git"] = None
    sync_stale: bool = False             # last "pull ok" was 23 minutes ago
    interrupted: bool = False            # wcapi-update succeeded 10 minutes ago; wcapi-apply never
                                         # ran; refs/wcapi/previous is set

SCENARIOS: dict[str, Scenario]   # keys: ok, update-fails, health-fails, setup-incomplete,
                                 # reconnect, interrupted, sync-stale

class SimServer:   # implements Server
    def __init__(self, root: Path, scenario: Scenario | None = None, *, realtime: bool = False): ...
    scenario: Scenario                   # read on every call, so a test may change it mid-run
    restarts: list[tuple[str, ...]]      # every restart() call
    started: list[str]                   # every start() call
    dirty: bool = False                  # git().dirty
    pending_subjects: list[str] | None = None        # overrides the pending commit subjects
    extra_changed_paths: list[tuple[str, str]]       # appended to git().changed_paths after a fetch
    def log(self, unit: str, message: str, priority: int = 6) -> None: ...  # at the simulated time
```

  Simulation rules (all on the simulated clock, which starts at `2026-12-11T12:00:00Z`; `sleep` advances it, and also awaits `asyncio.sleep(seconds)` when `realtime`, else `asyncio.sleep(0)`):
  - `root/esi-api.env` and `root/wcapi-sync.env` are created (mode 660) from the two `deploy/*.env.example` texts with three tokens (`alice-frontend`: both features; `bob-sheets`: `MARKETS`; `status-page`: none), `WCAPI_TURSO_URL=libsql://wcmkt-demo.turso.io`, and a non-blank `WCAPI_TURSO_AUTH_TOKEN`.
  - Start state: both services `active` since 3 h 12 min before the clock; last `pull ok` 2 minutes ago; head `a81d251…` "fix: canonical fit doctrine names, OpenAPI price docs, empty sync token, and pragma order"; `remote == head`, `fetched_at` 1 minute ago.
  - `start(FETCH_UNIT)`: `activating` for 2 s, then `remote`/`pending` show `scenario.pending` commits ("feat: MCP server at /mcp", "fix: strip whitespace from sync token") and `changed_paths` includes `("M", "deploy/esi-api.service")` when `service_file_change`, plus `("M", "src/wcapi/admin/app.py")`.
  - `start(UPDATE_UNIT)`: `activating`; head moves to `remote` after 3 s (download); unit finishes `success` after 8 s more (packages); then `APPLY_UNIT` is `activating` for 3 s and both services get a new `active_since` at its end. `fail_step` ends the named step with the unit `failed`, result `exit-code`, and no later step runs. `refs/wcapi/previous` is recorded at the start.
  - `start(ROLLBACK_UNIT)`: same timeline, head moves back to the recorded previous commit; never fails.
  - `restart(units)`: each unit gets `active_since = now` after 2 s of simulated time.
  - After any service start, `api_status()` is `None` for 1 s and then `401`, unless a `api_down_*` condition holds (then `None`, and the unit turns `failed` after 5 s and logs `ERROR:    Application startup failed. Exiting.`); `SYNC_UNIT` logs `INFO wcapi.sync: pull ok changed=False in 0.4s` 3 s after it starts.
  - `journal` returns the simulated lines (systemd-style "Started …" lines plus the service lines) filtered by unit, `since` and `after`.

- Produces, in `tests/admin_util.py`: `async def settle(pilot) -> None` (`await pilot.app.workers.wait_for_complete(); await pilot.pause()`) and `def text_of(app, selector: str) -> str` (plain text of one widget on the current screen).

- [ ] **Step 1: Write the failing tests** in `tests/test_admin_sim.py`

```python
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from wcapi import tokens
from wcapi.admin.backend import (
    API_UNIT, APPLY_UNIT, FETCH_UNIT, SYNC_UNIT, UPDATE_UNIT, LogLine, NotPermitted,
    Preflight, is_error,
)
from wcapi.admin.sim import SCENARIOS, Scenario, SimServer


def line(message: str, priority: int = 6) -> LogLine:
    return LogLine(datetime(2026, 12, 11, tzinfo=UTC), API_UNIT, message, priority, "c")


def test_is_error():
    assert is_error(line("x", priority=3))
    assert is_error(line("2026-12-11 ERROR wcapi.sync: pull failed"))
    assert is_error(line("Traceback (most recent call last):"))
    assert not is_error(line("INFO wcapi.sync: pull ok changed=False in 0.4s"))
    assert not is_error(line("GET /api/market/errors 200"))


def test_preflight_problem_order():
    ok = Preflight(True, True, True, True, True)
    assert ok.problem is None
    assert Preflight(False, True, True, True, False).problem == (
        "Disconnect and reconnect to finish setup."
    )
    assert "wcapi-admin group" in (Preflight(False, True, True, False, False).problem or "")
    assert "/etc/wcapi" in (Preflight(False, True, True, True, True).problem or "")


async def test_sim_starts_healthy_with_three_tokens(tmp_path: Path):
    sim = SimServer(tmp_path)
    assert (await sim.unit(API_UNIT)).active_state == "active"
    assert await sim.api_status() == 401
    assert [u.username for u in tokens.users(sim.api_env)] == [
        "alice-frontend", "bob-sheets", "status-page",
    ]
    assert (await sim.git()).pending == ()


async def test_fetch_reveals_pending_changes(tmp_path: Path):
    sim = SimServer(tmp_path)
    await sim.start(FETCH_UNIT)
    assert (await sim.unit(FETCH_UNIT)).active_state == "activating"
    await sim.sleep(2)
    git = await sim.git()
    assert [c.subject for c in git.pending] == [
        "feat: MCP server at /mcp", "fix: strip whitespace from sync token",
    ]
    assert ("M", "deploy/esi-api.service") in git.changed_paths


async def test_update_runs_apply_and_restarts_services(tmp_path: Path):
    sim = SimServer(tmp_path)
    await sim.start(FETCH_UNIT)
    await sim.sleep(2)
    before = (await sim.unit(API_UNIT)).active_since
    target = (await sim.git()).remote
    await sim.start(UPDATE_UNIT)
    await sim.sleep(11)
    assert (await sim.unit(UPDATE_UNIT)).result == "success"
    assert (await sim.unit(APPLY_UNIT)).active_state == "activating"
    await sim.sleep(3)
    git = await sim.git()
    assert git.head == target and git.has_previous
    after = (await sim.unit(API_UNIT)).active_since
    assert before and after and after > before


async def test_failed_packages_step_leaves_apply_untouched(tmp_path: Path):
    sim = SimServer(tmp_path, Scenario(fail_step="packages"))
    await sim.start(FETCH_UNIT)
    await sim.sleep(2)
    await sim.start(UPDATE_UNIT)
    await sim.sleep(30)
    assert (await sim.unit(UPDATE_UNIT)).active_state == "failed"
    assert (await sim.unit(APPLY_UNIT)).finished_at is None


async def test_restart_then_sync_logs_pull_ok(tmp_path: Path):
    sim = SimServer(tmp_path)
    since = sim.now()
    await sim.restart([SYNC_UNIT])
    await sim.sleep(4)
    assert sim.restarts == [(SYNC_UNIT,)]
    assert any("pull ok" in ln.message for ln in await sim.journal([SYNC_UNIT], since=since))
    assert (await sim.last_line(SYNC_UNIT, "pull ok")) is not None


async def test_not_permitted_scenario(tmp_path: Path):
    sim = SimServer(tmp_path, SCENARIOS["setup-incomplete"])
    with pytest.raises(NotPermitted):
        await sim.restart([API_UNIT])


async def test_sleep_is_instant_unless_realtime(tmp_path: Path):
    sim = SimServer(tmp_path)
    start = sim.now()
    await sim.sleep(3600)
    assert sim.now() - start == timedelta(hours=1)
```

- [ ] **Step 2: Run** `uv run pytest -q tests/test_admin_sim.py` — fails on import.
- [ ] **Step 3: Implement `backend.py`** exactly as listed.
- [ ] **Step 4: Implement `sim.py`** following the simulation rules. Keep one sorted list of `(time, callback)` events; `sleep` applies every event up to the new time.
- [ ] **Step 5: Implement `tests/admin_util.py`.**
- [ ] **Step 6: Run** `uv run pytest -q tests/test_admin_sim.py` — all pass. `uv run pyright` — `SimServer` must be assignable to `Server` (add `_: Server = SimServer(Path("."))`-style check inside `if TYPE_CHECKING:` at the end of `sim.py`).
- [ ] **Step 7: Commit** — `feat: server interface and simulated server for wcapi admin`

### Task 4: Health checks and the write-restart-check flow

**Files:**
- Create: `src/wcapi/admin/health.py`, `tests/test_admin_health.py`

**Interfaces:**
- Consumes: `Server`, `SimServer`, `is_error`, `envfile` backups.
- Produces:

```python
@dataclass(frozen=True)
class HealthResult:
    ok: bool
    summary: str                  # one plain sentence (two when two services were checked)
    details: tuple[str, ...] = () # last log lines, oldest first

API_TIMEOUT, SYNC_TIMEOUT, POLL = 30.0, 90.0, 0.5

async def check_api(server: Server, *, since: datetime) -> HealthResult
async def check_sync(server: Server, *, since: datetime) -> HealthResult
async def check_units(server: Server, units: Sequence[str], *, since: datetime) -> HealthResult
async def restart_and_check(server: Server, units: Sequence[str]) -> HealthResult
async def apply_and_check(server: Server, files: Sequence[Path], units: Sequence[str],
                          write: Callable[[], T]) -> tuple[T, HealthResult]
async def put_back(server: Server, files: Sequence[Path], units: Sequence[str]) -> HealthResult
```

  - `check_api`: poll every `POLL` s with `server.sleep` for up to `API_TIMEOUT`. Pass when the unit is `active` and `api_status() == 401`. Fail at once when the unit is `failed`. Summaries: `"The API is running and answering."`, `"The API stopped right after starting."`, `"The API did not answer within 30 seconds."`.
  - `check_sync`: pass when the unit is `active` and a journal line since `since` contains `pull ok`. Fail at once on a `failed` unit or a line where `is_error`. Summaries: `"The data sync is running and pulled successfully."`, `"The data sync stopped right after starting."`, `"The data sync reported an error."`, `"The data sync has not pulled successfully within 90 seconds."`.
  - On failure `details` is the last 15 journal messages of that unit since `since`.
  - `check_units` runs the check for each of `API_UNIT` / `SYNC_UNIT` present in `units`, and joins summaries with a space; `ok` is all of them.
  - `restart_and_check`: `since = server.now()`, `await server.restart(units)`, `check_units`. `NotPermitted` is not caught.
  - `apply_and_check`: `ensure_backup` each file → `value = write()` → `restart_and_check` → if ok, `refresh_backup` each file. Returns `(value, result)`.
  - `put_back`: `restore_backup` each file → `restart_and_check`.

- [ ] **Step 1: Write the failing tests** in `tests/test_admin_health.py`

```python
from pathlib import Path

import pytest

from wcapi import envfile, tokens
from wcapi.admin import health
from wcapi.admin.backend import API_UNIT, SYNC_UNIT, NotPermitted
from wcapi.admin.sim import Scenario, SimServer


async def test_restart_api_checks_only_the_api(tmp_path: Path):
    sim = SimServer(tmp_path)
    start = sim.now()
    result = await health.restart_and_check(sim, [API_UNIT])
    assert result.ok and result.summary == "The API is running and answering."
    assert sim.restarts == [(API_UNIT,)]
    assert (sim.now() - start).total_seconds() < 10  # did not wait for a data pull


async def test_restart_both_waits_for_pull(tmp_path: Path):
    result = await health.restart_and_check(SimServer(tmp_path), [SYNC_UNIT, API_UNIT])
    assert result.ok
    assert result.summary == (
        "The API is running and answering. The data sync is running and pulled successfully."
    )


async def test_api_that_never_answers_fails_with_details(tmp_path: Path):
    sim = SimServer(tmp_path, Scenario(api_down_after_env_change=True))
    _, result = await health.apply_and_check(
        sim, [sim.api_env], [API_UNIT], lambda: tokens.add(sim.api_env, "carol", [])
    )
    assert not result.ok
    assert result.summary == "The API stopped right after starting."
    assert result.details


async def test_failed_change_keeps_the_old_backup_and_put_back_restores_it(tmp_path: Path):
    sim = SimServer(tmp_path, Scenario(api_down_after_env_change=True))
    original = sim.api_env.read_text()
    await health.apply_and_check(
        sim, [sim.api_env], [API_UNIT], lambda: tokens.add(sim.api_env, "carol", [])
    )
    assert envfile.backup_path(sim.api_env).read_text() == original
    result = await health.put_back(sim, [sim.api_env], [API_UNIT])
    assert result.ok and sim.api_env.read_text() == original


async def test_successful_change_refreshes_the_backup(tmp_path: Path):
    sim = SimServer(tmp_path)
    token, result = await health.apply_and_check(
        sim, [sim.api_env], [API_UNIT], lambda: tokens.add(sim.api_env, "carol", [])
    )
    assert result.ok and len(token) > 20
    assert envfile.backup_path(sim.api_env).read_text() == sim.api_env.read_text()


async def test_not_permitted_propagates(tmp_path: Path):
    sim = SimServer(tmp_path, Scenario(not_permitted=True))
    with pytest.raises(NotPermitted):
        await health.restart_and_check(sim, [API_UNIT])
```

- [ ] **Step 2: Run** `uv run pytest -q tests/test_admin_health.py` — fails on import.
- [ ] **Step 3: Implement `health.py`.**
- [ ] **Step 4: Run** the same command — all pass.
- [ ] **Step 5: Commit** — `feat: health checks and the write-restart-check flow`

### Task 5: Update progress, Home notices, manual steps

**Files:**
- Create: `src/wcapi/admin/updates.py`, `tests/test_admin_updates.py`

**Interfaces:**
- Consumes: `UnitState`, `GitState`.
- Produces:

```python
STEPS = ("Download the new version", "Install packages", "Install service files",
         "Restart services", "Check that the API answers")
StepState = Literal["waiting", "running", "done", "failed"]

@dataclass(frozen=True)
class UpdateSnapshot:
    started_at: datetime
    start_head: str        # HEAD sha when the job was started
    head: str
    job: UnitState         # wcapi-update or wcapi-rollback
    apply: UnitState
    api: UnitState
    sync: UnitState

def progress(s: UpdateSnapshot) -> tuple[StepState, StepState, StepState, StepState]
def units_finished(s: UpdateSnapshot) -> bool     # first four steps all done
def units_failed(s: UpdateSnapshot) -> bool       # any of them failed

@dataclass(frozen=True)
class Notice:
    text: str
    action: Literal[None, "watch", "rollback", "restart", "update"]

def home_notices(*, now: datetime, update: UnitState, rollback: UnitState, apply: UnitState,
                 api: UnitState, sync: UnitState, git: GitState, last_pull: datetime | None,
                 interval_minutes: float) -> list[Notice]

def service_file_changes(changed_paths) -> list[str]   # file names, M or A, directly in deploy/
def manual_steps(changed_paths) -> list[str]           # paths
def tool_changed(changed_paths) -> bool
```

  `progress` rules. A unit "has finished this run" when it is not `activating` and its `finished_at` is at or after `started_at`:

  | Condition | Steps 1–4 |
  |---|---|
  | job has not finished this run, `head == start_head` | running, waiting, waiting, waiting |
  | job has not finished this run, `head != start_head` | done, running, waiting, waiting |
  | job failed this run (`active_state == "failed"` or `result != "success"`), head unchanged | failed, waiting, waiting, waiting |
  | job failed this run, head changed | done, failed, waiting, waiting |
  | job succeeded; apply has not finished since the job; no service has `active_since >= job.finished_at` | done, done, running, waiting |
  | same, but a service has restarted | done, done, done, running |
  | apply failed since the job; no service restarted | done, done, failed, waiting |
  | apply failed since the job; a service restarted | done, done, done, failed |
  | apply succeeded since the job | done, done, done, done |

  `home_notices`, in this order. The latest job is whichever of update/rollback has the later `finished_at`; a unit with no `finished_at` does not count. An earlier failed job followed by a later successful one produces no notice from rules 2–4:
  1. update, rollback or apply is `activating` → `Notice("An update is in progress.", "watch")`, and rules 2–4 are skipped.
  2. the latest job is `failed` or has `result != "success"`; or apply is `failed` or has `result != "success"` and has no `finished_at`, or there is no latest job, or apply's `finished_at` is at or after the latest job's → `Notice("The last update failed.", "rollback" if git.has_previous else None)`.
  3. the latest job succeeded and apply has no `finished_at` at or after it → `Notice("The last update did not finish.", "rollback" if git.has_previous else None)`.
  4. apply succeeded after the latest job, but the API or the data sync has `active_since` earlier than the job's `finished_at` → `Notice("The services are still running the older version.", "restart")`.
  5. `git.pending` → `"1 change is ready to install"` / `"N changes are ready to install"`, action `"update"`.
  6. `last_pull is None` → `"Data sync has not pulled successfully since it started"`; older than `3 * interval_minutes` → `f"Data sync has not pulled successfully for {whole minutes} minutes"`. Action `None`.

  `manual_steps`: paths under `deploy/` whose name is `Caddyfile` or `wcapi-setup.sh`, or ends in `.rules`, or is an added (`A`) `deploy/*.service`. `tool_changed`: any path starting `src/wcapi/admin/`, or equal to `uv.lock`.

- [ ] **Step 1: Write the failing tests** in `tests/test_admin_updates.py`

```python
from datetime import UTC, datetime, timedelta

from wcapi.admin.backend import Commit, GitState, UnitState
from wcapi.admin.updates import (
    Notice, UpdateSnapshot, home_notices, manual_steps, progress, service_file_changes,
    tool_changed, units_failed, units_finished,
)

T0 = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)


def at(seconds: int) -> datetime:
    return T0 + timedelta(seconds=seconds)


IDLE = UnitState("inactive", "success", None, None)
RUNNING = UnitState("activating", "success", None, None)
OLD = UnitState("active", "success", at(-3600), None)


def done(seconds: int) -> UnitState:
    return UnitState("inactive", "success", None, at(seconds))


def failed(seconds: int) -> UnitState:
    return UnitState("failed", "exit-code", None, at(seconds))


def up(seconds: int) -> UnitState:
    return UnitState("active", "success", at(seconds), None)


def snap(**kw) -> UpdateSnapshot:
    base = dict(started_at=T0, start_head="a", head="a", job=RUNNING, apply=IDLE, api=OLD, sync=OLD)
    return UpdateSnapshot(**{**base, **kw})


def test_progress_through_a_good_update():
    assert progress(snap()) == ("running", "waiting", "waiting", "waiting")
    assert progress(snap(head="b")) == ("done", "running", "waiting", "waiting")
    assert progress(snap(head="b", job=done(11))) == ("done", "done", "running", "waiting")
    assert progress(snap(head="b", job=done(11), apply=RUNNING, sync=up(12))) == (
        "done", "done", "done", "running",
    )
    final = snap(head="b", job=done(11), apply=done(14), api=up(14), sync=up(13))
    assert progress(final) == ("done", "done", "done", "done")
    assert units_finished(final) and not units_failed(final)


def test_progress_ignores_a_result_from_an_earlier_run():
    assert progress(snap(job=failed(-500))) == ("running", "waiting", "waiting", "waiting")


def test_progress_marks_the_failed_step():
    assert progress(snap(job=failed(2))) == ("failed", "waiting", "waiting", "waiting")
    assert progress(snap(head="b", job=failed(9))) == ("done", "failed", "waiting", "waiting")
    s = snap(head="b", job=done(11), apply=failed(12))
    assert progress(s) == ("done", "done", "failed", "waiting") and units_failed(s)
    assert progress(snap(head="b", job=done(11), apply=failed(13), sync=up(12))) == (
        "done", "done", "done", "failed",
    )


def git(pending: int = 0, previous: bool = True) -> GitState:
    commits = tuple(Commit(f"{i:040x}", f"change {i}") for i in range(pending))
    return GitState(Commit("a" * 40, "head"), None, commits, (), False, None, previous)


def notices(**kw) -> list[Notice]:
    base = dict(now=T0, update=IDLE, rollback=IDLE, apply=IDLE, api=OLD, sync=OLD, git=git(),
                last_pull=at(-120), interval_minutes=5)
    return home_notices(**{**base, **kw})


def test_no_notices_when_all_is_well():
    assert notices() == []


def test_update_notices():
    assert notices(update=RUNNING) == [Notice("An update is in progress.", "watch")]
    assert notices(update=failed(-600)) == [Notice("The last update failed.", "rollback")]
    assert notices(update=failed(-600), git=git(previous=False)) == [
        Notice("The last update failed.", None)
    ]
    assert notices(update=done(-600)) == [Notice("The last update did not finish.", "rollback")]
    assert notices(update=done(-600), apply=done(-590), api=up(-590), sync=up(-590)) == []
    assert notices(update=done(-600), apply=done(-590), api=up(-590), sync=OLD) == [
        Notice("The services are still running the older version.", "restart")
    ]


def test_only_the_latest_job_counts():
    # A failed update stays "failed" in systemd after a successful put-back. Do not report it.
    good_put_back = dict(rollback=done(-300), apply=done(-290), api=up(-290), sync=up(-290))
    assert notices(update=failed(-600), **good_put_back) == []
    assert notices(update=failed(-600), rollback=failed(-300)) == [
        Notice("The last update failed.", "rollback")
    ]
    assert notices(update=done(-600), apply=failed(-590)) == [
        Notice("The last update failed.", "rollback")
    ]
    assert notices(update=done(-900), **good_put_back) == []


def test_pending_and_stale_sync_notices():
    assert notices(git=git(1)) == [Notice("1 change is ready to install", "update")]
    assert notices(git=git(2)) == [Notice("2 changes are ready to install", "update")]
    assert notices(last_pull=at(-23 * 60)) == [
        Notice("Data sync has not pulled successfully for 23 minutes", None)
    ]
    assert notices(last_pull=at(-14 * 60)) == []


def test_changed_path_helpers():
    paths = (("M", "deploy/esi-api.service"), ("A", "deploy/new.service"), ("M", "deploy/Caddyfile"),
             ("M", "deploy/48-wcapi-admin.rules"), ("M", "deploy/README.md"),
             ("M", "deploy/rehearsal/x.service"), ("M", "src/wcapi/api/main.py"))
    assert service_file_changes(paths) == ["esi-api.service", "new.service"]
    assert manual_steps(paths) == [
        "deploy/new.service", "deploy/Caddyfile", "deploy/48-wcapi-admin.rules",
    ]
    assert not tool_changed(paths)
    assert tool_changed((("M", "uv.lock"),)) and tool_changed((("M", "src/wcapi/admin/app.py"),))
```

- [ ] **Step 2: Run** `uv run pytest -q tests/test_admin_updates.py` — fails on import.
- [ ] **Step 3: Implement `updates.py`** from the two rule lists.
- [ ] **Step 4: Run** — all pass.
- [ ] **Step 5: Commit** — `feat: update progress and Home notices`

### Task 6: Settings view, validation and changes

**Files:**
- Create: `src/wcapi/admin/settings.py`, `tests/test_admin_settings.py`

**Interfaces:**
- Consumes: `envfile`, `SYNC_UNIT`, `API_UNIT`.
- Produces:

```python
class SettingsError(Exception): ...        # one sentence for the screen

@dataclass(frozen=True)
class SettingsView:
    interval_minutes: float                # WCAPI_SYNC_INTERVAL_MINUTES, 5 when absent
    turso_url: str                         # "" when absent
    credential_set: bool
    any_origin: bool                       # WCAPI_CORS_ALLOW_ORIGINS absent or ["*"]
    origins: tuple[str, ...]               # () when any_origin

def load(api_env: Path, sync_env: Path) -> SettingsView
def parse_interval(text: str) -> int       # "Enter a whole number of minutes from 1 to 1440."
def parse_origins(text: str) -> tuple[str, ...]
    # split on commas, spaces and newlines; each must match https://host[:port] with no path;
    # at least one. Error: "Each website must look like https://example.com"
def parse_credential(text: str) -> str     # stripped; "The credential can't be blank."

@dataclass(frozen=True)
class Edit:
    path: Path
    key: str
    value: str
    unit: str                              # the service that must restart

def edits(view: SettingsView, api_env: Path, sync_env: Path, *, interval: int, any_origin: bool,
          origins: tuple[str, ...], credential: str | None) -> list[Edit]
    # only what differs, in the order: interval, credential, origins
def write(edits: Sequence[Edit]) -> None   # re-reads each file, sets its keys, writes it once
```

  `repr(Edit)` for key `WCAPI_TURSO_AUTH_TOKEN` must not contain the value (use `field(repr=False)` on `value`).

- [ ] **Step 1: Write the failing tests** in `tests/test_admin_settings.py`

```python
from pathlib import Path

import pytest

from wcapi import envfile, tokens
from wcapi.admin import settings
from wcapi.admin.backend import API_UNIT, SYNC_UNIT
from wcapi.admin.sim import SimServer


@pytest.fixture
def sim(tmp_path: Path) -> SimServer:
    return SimServer(tmp_path)


def test_load_defaults(sim: SimServer):
    view = settings.load(sim.api_env, sim.sync_env)
    assert view == settings.SettingsView(5, "libsql://wcmkt-demo.turso.io", True, True, ())


@pytest.mark.parametrize("text", ["0", "1441", "2.5", "five", "", "-3"])
def test_parse_interval_rejects(text: str):
    with pytest.raises(settings.SettingsError, match="1 to 1440"):
        settings.parse_interval(text)


def test_parse_interval_accepts_bounds():
    assert settings.parse_interval(" 1 ") == 1 and settings.parse_interval("1440") == 1440


def test_parse_origins():
    assert settings.parse_origins("https://a.example, https://b.example:8443") == (
        "https://a.example", "https://b.example:8443",
    )
    for bad in ["", "http://a.example", "https://a.example/path", "a.example", "https://"]:
        with pytest.raises(settings.SettingsError, match="https://example.com"):
            settings.parse_origins(bad)


def test_edits_lists_only_what_changed(sim: SimServer):
    view = settings.load(sim.api_env, sim.sync_env)
    same = dict(interval=5, any_origin=True, origins=(), credential=None)
    assert settings.edits(view, sim.api_env, sim.sync_env, **same) == []
    changed = settings.edits(view, sim.api_env, sim.sync_env,
                             interval=10, any_origin=False, origins=("https://a.example",),
                             credential="new-secret")
    assert [(e.path, e.key, e.unit) for e in changed] == [
        (sim.sync_env, "WCAPI_SYNC_INTERVAL_MINUTES", SYNC_UNIT),
        (sim.sync_env, "WCAPI_TURSO_AUTH_TOKEN", SYNC_UNIT),
        (sim.api_env, "WCAPI_CORS_ALLOW_ORIGINS", API_UNIT),
    ]
    assert changed[2].value == '["https://a.example"]'
    assert "new-secret" not in repr(changed)


def test_write_rereads_the_file_so_a_new_token_survives(sim: SimServer):
    view = settings.load(sim.api_env, sim.sync_env)  # the screen opens
    tokens.add(sim.api_env, "issued-meanwhile", ["MARKETS"])  # another session
    settings.write(settings.edits(view, sim.api_env, sim.sync_env, interval=5, any_origin=False,
                                  origins=("https://a.example",), credential=None))
    assert "issued-meanwhile" in [u.username for u in tokens.users(sim.api_env)]
    lines = envfile.read_lines(sim.api_env)
    assert envfile.get_value(lines, "WCAPI_CORS_ALLOW_ORIGINS") == '["https://a.example"]'


def test_write_keeps_turso_url_and_replaces_credential(sim: SimServer):
    view = settings.load(sim.api_env, sim.sync_env)
    settings.write(settings.edits(view, sim.api_env, sim.sync_env, interval=5, any_origin=True,
                                  origins=(), credential="new-secret"))
    lines = envfile.read_lines(sim.sync_env)
    assert envfile.get_value(lines, "WCAPI_TURSO_AUTH_TOKEN") == "new-secret"
    assert envfile.get_value(lines, "WCAPI_TURSO_URL") == "libsql://wcmkt-demo.turso.io"
```

- [ ] **Step 2: Run** `uv run pytest -q tests/test_admin_settings.py` — fails on import.
- [ ] **Step 3: Implement `settings.py`.**
- [ ] **Step 4: Run** — all pass.
- [ ] **Step 5: Commit** — `feat: settings view, validation and edits`

### Task 7: The app, the Home screen and `--demo`

**Files:**
- Modify: `pyproject.toml` (add `"textual>=8.2,<9"`; add script `wcapi-admin = "wcapi.admin.app:run"`), `uv.lock` (`uv lock`)
- Create: `src/wcapi/admin/app.py`, `src/wcapi/admin/admin.tcss`, `src/wcapi/admin/screens/__init__.py`, `src/wcapi/admin/screens/home.py`, `src/wcapi/admin/screens/setup.py`, `tests/test_admin_home.py`
- Modify: `pyproject.toml` `[tool.hatch.build.targets.wheel]` only if `admin.tcss` is not packaged (check with `uv build` + `unzip -l`)

**Interfaces:**
- Consumes: `Server`, `SimServer`, `SCENARIOS`, `home_notices`, `settings.load`.
- Produces:
  - `class AdminApp(App[str])` with `__init__(self, server: Server)`, attribute `server`, `CSS_PATH = "admin.tcss"`, `TITLE = "wcapi admin"`; sets `self.theme = "ansi-dark"` in `on_mount`, then pushes `HomeScreen`.
  - `AdminApp.setup_incomplete(self, message: str) -> None` — replaces the screen stack with `SetupScreen(message)`. Every screen calls this when it catches `NotPermitted`, with `"Setup incomplete: this account may not manage the services."`.
  - `main(argv: list[str] | None = None) -> int` — options `--demo` and `--scenario NAME` (choices `SCENARIOS`, default `ok`, implies demo data). Demo uses `SimServer(Path(tempfile.mkdtemp(prefix="wcapi-admin-demo-")), scenario, realtime=True)`; otherwise `RealServer()` (Task 13; until then `main` without `--demo` prints `"wcapi-admin: only --demo works in this build"` and returns 2). When the app's return value is `"reopen"`, `os.execv(sys.argv[0], sys.argv)`.
  - `run() -> None` — `sys.exit(main())`.
  - `crash_report(text: str) -> Path` — writes `text` to `~/.cache/wcapi-admin/last-error.txt` (creating the directory) and returns the path. `AdminApp._fatal_error` is overridden to call it with `traceback.format_exc()` and close the app without printing; `main` then prints `"wcapi admin hit a problem and closed. Details were saved to <path>."` and returns 1.
  - `preload() -> None` — imports every submodule of `wcapi.admin`, `textual` and `rich` (`pkgutil.walk_packages`), ignoring any exception from an individual import.
  - `HomeScreen` ids: `#api-status`, `#sync-status`, `#version`, `#version-check`, `#notices`, `#menu` (an `OptionList` whose option ids are `update`, `restart`, `tokens`, `logs`, `settings`). Bindings: `r` refresh, `q` quit. A `Footer` lists the keys.
  - `HomeScreen` behaviour: on mount (in a worker) run `preflight`; if it has a `problem`, call `app.setup_incomplete`. Else refresh status, then `start(FETCH_UNIT)`, wait until it is not `activating`, refresh again. `NotPermitted` from the fetch → `app.setup_incomplete`. A 3-second interval refreshes service state. Status lines read `● running   up 3h 12m`, `● running   last pull 2 min ago`, `● stopped`, `● failed`. `#version` is `<short sha>  <subject truncated to fit>`. `#version-check` is `✓ up to date · checked 1 min ago` or `2 changes on GitHub · checked just now`. `#notices` shows one line per `Notice`. A notice whose action is `rollback`, `restart` or `watch` also adds an entry at the top of `#menu`, with option id `notice-rollback` ("Put back previous version"), `notice-restart` ("Restart the services") or `notice-watch` ("Watch the update"); the entry disappears when the notice does. `r` also starts `FETCH_UNIT` again. Selecting a menu entry pushes that screen (screens not built yet show `notify("Not built yet")`).
  - `SetupScreen(message)`: `#setup-message` shows the message; a second line says `"Ask for help with this message, or run the setup script again."`; `q` quits. No menu.
  - A terminal narrower than 60 columns or shorter than 15 rows shows only `"Make this window larger."` (id `#too-small`) until resized.

- [ ] **Step 1: Write the failing tests** in `tests/test_admin_home.py`

```python
from pathlib import Path

import pytest

from textual.widgets import OptionList

from admin_util import settle, text_of
from wcapi.admin.app import AdminApp, crash_report, main, preload
from wcapi.admin.screens.home import HomeScreen
from wcapi.admin.screens.setup import SetupScreen
from wcapi.admin.sim import SCENARIOS, Scenario, SimServer


async def test_home_shows_status_version_and_pending_changes(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(pilot)
        assert isinstance(app.screen, HomeScreen)
        assert app.theme == "ansi-dark"
        assert "running" in text_of(app, "#api-status") and "up 3h 12m" in text_of(app, "#api-status")
        assert "last pull 2 min ago" in text_of(app, "#sync-status")
        assert text_of(app, "#version").startswith("a81d251")
        assert "2 changes on GitHub" in text_of(app, "#version-check")
        assert "2 changes are ready to install" in text_of(app, "#notices")
        assert sim.started == ["wcapi-fetch.service"]


async def test_home_fits_80x24_and_survives_a_small_window(tmp_path: Path):
    app = AdminApp(SimServer(tmp_path))
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(pilot)
        menu = app.screen.query_one("#menu")
        assert menu.region.bottom <= 23 and menu.region.height >= 5  # all five entries visible
        await pilot.resize_terminal(50, 12)
        await pilot.pause()
        assert text_of(app, "#too-small") == "Make this window larger."
        await pilot.resize_terminal(80, 24)
        await pilot.pause()
        assert not app.screen.query("#too-small")


@pytest.mark.parametrize(
    ("scenario", "expected"),
    [
        (Scenario(stale_session=True), "Disconnect and reconnect to finish setup."),
        (Scenario(missing="settings"), "/etc/wcapi"),
        (Scenario(not_permitted=True), "may not manage the services"),
    ],
)
async def test_setup_problems_show_the_setup_screen(tmp_path: Path, scenario, expected):
    app = AdminApp(SimServer(tmp_path, scenario))
    async with app.run_test() as pilot:
        await settle(pilot)
        assert isinstance(app.screen, SetupScreen)
        assert expected in text_of(app, "#setup-message")


async def test_stale_sync_and_interrupted_update_notices(tmp_path: Path):
    app = AdminApp(SimServer(tmp_path, SCENARIOS["sync-stale"]))
    async with app.run_test() as pilot:
        await settle(pilot)
        assert "has not pulled successfully for 23 minutes" in text_of(app, "#notices")
    app = AdminApp(SimServer(tmp_path / "b", SCENARIOS["interrupted"]))
    async with app.run_test() as pilot:
        await settle(pilot)
        assert "The last update did not finish." in text_of(app, "#notices")
        menu = app.screen.query_one("#menu", OptionList)
        assert menu.get_option_at_index(0).id == "notice-rollback"


def test_crash_report_and_preload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    path = crash_report("Traceback: boom")
    assert path == tmp_path / ".cache/wcapi-admin/last-error.txt"
    assert path.read_text() == "Traceback: boom"
    preload()
    import sys
    assert "wcapi.admin.screens.home" in sys.modules


def test_main_rejects_an_unknown_scenario(capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit):
        main(["--scenario", "nope"])
```

- [ ] **Step 2: Run** `uv run pytest -q tests/test_admin_home.py` — fails on import.
- [ ] **Step 3: Add the dependency and script**, run `uv lock && uv sync`.
- [ ] **Step 4: Implement** `app.py`, `admin.tcss`, `screens/home.py`, `screens/setup.py`. Styling: rounded border titled `wcapi admin` with the host as border subtitle; `$success` for running, `$warning` for starting/working, `$error` for failed; `$accent` for the focused item; technical names in `$text-muted`.
- [ ] **Step 5: Run** `uv run pytest -q tests/test_admin_home.py` — all pass. Then run `uv run wcapi-admin --demo` in a real terminal and look at it; then `uv run wcapi-admin --scenario reconnect`.
- [ ] **Step 6: Check packaging:** `uv build --wheel -o /tmp/wcapi-wheel && unzip -l /tmp/wcapi-wheel/*.whl | grep admin.tcss` prints one line.
- [ ] **Step 7: Commit** — `feat: wcapi-admin app, Home screen and demo mode`

### Task 8: Shared widgets and the Restart screen

**Files:**
- Create: `src/wcapi/admin/widgets.py`, `src/wcapi/admin/screens/restart.py`, `tests/test_admin_restart.py`
- Modify: `src/wcapi/admin/screens/home.py` (menu entry opens `RestartScreen`; the `restart` notice action too)

**Interfaces:**
- Consumes: `restart_and_check`, `HealthResult`, `StepState`.
- Produces, in `widgets.py`:
  - `ConfirmDialog(ModalScreen[bool])` — `__init__(self, text: str, *, yes: str, no: str = "Cancel")`; ids `#confirm-text`, `#confirm-no` (focused on open), `#confirm-yes`; Esc dismisses `False`.
  - `StepList(Static)` — `__init__(self, labels: Sequence[str], **kw)`; `set_states(self, states: Sequence[StepState]) -> None`; renders one line per step with `·` waiting, `◐` running, `✓` done, `✗` failed.
  - `ResultPanel(Vertical)` — `show(self, result: HealthResult, *, actions: Sequence[tuple[str, str]] = ()) -> None` where each action is `(button id, label)`; ids `#result` (class `ok` or `failed`; text is `result.summary`), `#details` (a collapsed `Collapsible` titled "Details" holding `result.details`, shown only when there are details). `clear()` hides it. Button presses bubble to the screen.
  - `API_PAUSE = "The API will be unavailable for about 2 seconds."` and `SYNC_PAUSE = "Data pulls pause for a few seconds."`
- Produces, in `restart.py`: `RestartScreen` with `#restart-choice` (`OptionList`, option ids `api`, `sync`, `both`), a `ResultPanel`, Esc to go back. Confirmation text: `"Restart the API? " + API_PAUSE`, `"Restart the data sync? " + SYNC_PAUSE`, `"Restart both? " + API_PAUSE + " " + SYNC_PAUSE`; yes label `"Restart"`. While the check runs, `#result` reads `"Restarting…"`.

- [ ] **Step 1: Write the failing tests** in `tests/test_admin_restart.py`

```python
from pathlib import Path

from admin_util import settle, text_of
from wcapi.admin.app import AdminApp
from wcapi.admin.backend import API_UNIT, SYNC_UNIT
from wcapi.admin.screens.restart import RestartScreen
from wcapi.admin.screens.setup import SetupScreen
from wcapi.admin.sim import Scenario, SimServer
from wcapi.admin.widgets import ConfirmDialog, StepList


async def open_restart(pilot) -> None:
    await settle(pilot)
    pilot.app.push_screen(RestartScreen())
    await pilot.pause()


async def test_restart_api_asks_first_with_cancel_focused(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test() as pilot:
        await open_restart(pilot)
        await pilot.press("enter")  # first choice: API
        await pilot.pause()
        assert isinstance(app.screen, ConfirmDialog)
        assert "unavailable for about 2 seconds" in text_of(app, "#confirm-text")
        assert app.focused is not None and app.focused.id == "confirm-no"
        await pilot.press("enter")  # Cancel
        await settle(pilot)
        assert sim.restarts == []


async def test_restart_both_reports_health(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test() as pilot:
        await open_restart(pilot)
        await pilot.press("down", "down", "enter")
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert sim.restarts == [(SYNC_UNIT, API_UNIT)]
        assert "The API is running and answering." in text_of(app, "#result")
        assert app.screen.query_one("#result").has_class("ok")


async def test_refused_restart_leads_to_setup_incomplete(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test() as pilot:
        await open_restart(pilot)
        sim.scenario.not_permitted = True
        await pilot.press("enter")
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert isinstance(app.screen, SetupScreen)


async def test_step_list_symbols(tmp_path: Path):
    app = AdminApp(SimServer(tmp_path))
    async with app.run_test() as pilot:
        await settle(pilot)
        steps = StepList(["One", "Two", "Three", "Four"], id="steps")
        await app.screen.mount(steps)
        steps.set_states(["done", "running", "waiting", "failed"])
        await pilot.pause()
        assert text_of(app, "#steps").splitlines() == ["✓ One", "◐ Two", "· Three", "✗ Four"]
```

- [ ] **Step 2: Run** `uv run pytest -q tests/test_admin_restart.py` — fails on import.
- [ ] **Step 3: Implement** `widgets.py` and `screens/restart.py`; wire the Home menu. Restarting both passes `[SYNC_UNIT, API_UNIT]` (the API unit is ordered after the data sync).
- [ ] **Step 4: Run** — all pass.
- [ ] **Step 5: Commit** — `feat: confirmation dialog, step list, result panel and Restart screen`

### Task 9: API tokens screen

**Files:**
- Create: `src/wcapi/admin/screens/tokens.py`, `tests/test_admin_tokens.py`
- Modify: `src/wcapi/admin/screens/home.py` (menu entry; `#menu` shows `3 issued` beside "API tokens")

**Interfaces:**
- Consumes: `tokens.users/add/set_features/replace/revoke/FEATURES/FEATURE_HELP/TokenError`, `apply_and_check`, `put_back`, `ConfirmDialog`, `ResultPanel`, `API_PAUSE`.
- Produces:
  - `TokensScreen` — `#tokens` (`DataTable`, row key = username, columns `Name`, one per feature title-cased, and a last column showing `freshness only` for a user with no features), `#token-count` (`"3 issued"`), bindings `n` New, `enter` Change access, `p` Replace, `x` Revoke, `escape` Back, a `ResultPanel`.
  - `TokenForm(ModalScreen[tuple[str, list[str]] | None])` — `__init__(self, *, username: str | None = None, features: frozenset[str] = frozenset())`. With a `username` the name field is read-only and the title is "Change access". Ids `#token-name`, one `Checkbox` per feature with id `#feature-<NAME>` and label `<Title>`, each followed by a dim `Static` with id `#help-<NAME>` showing `FEATURE_HELP` (it wraps inside the form; none when there is no help text), `#token-error`, `#token-save` (label "Create" or "Save"), `#token-cancel`. The line `"Neither box: /api/freshness only"` and `"Creating a token restarts the API (about 2 seconds)."` appear under the boxes. `#token-save` validates with `tokens.validate_username` and against existing names; a problem is shown in `#token-error` and the form stays open.
  - `TokenReveal(ModalScreen[None])` — `__init__(self, username: str, token: str)`; ids `#token-value` (the token on one line, `markup=False`), `#token-copy` (calls `app.copy_to_clipboard(token)` and shows `"Copied, if your terminal allows it."`), `#token-done` (label "I have the token"). Text: `"This is shown once."` and `"To select it by hand, hold Shift (Option on a Mac) and drag across it."` Esc does not close it.
  - Flows: New and Replace run `apply_and_check(server, [api_env], [API_UNIT], write)` and show `TokenReveal` when the result is ok. Change access and Revoke do the same without the reveal. Replace confirms with `"Replace the token for <name>? The old token stops working. " + API_PAUSE`; Revoke with `"Revoke the token for <name>? " + API_PAUSE`. A failed health check shows the `ResultPanel` with action `("put-back", "Put back previous settings")`, which runs `put_back`.

- [ ] **Step 1: Write the failing tests** in `tests/test_admin_tokens.py`

```python
from pathlib import Path

import pytest
from textual.widgets import Checkbox, DataTable, Input

from admin_util import settle, text_of
from wcapi import tokens
from wcapi.admin.app import AdminApp
from wcapi.admin.backend import API_UNIT
from wcapi.admin.screens.tokens import TokenForm, TokenReveal, TokensScreen
from wcapi.admin.sim import Scenario, SimServer
from wcapi.api.auth import hash_token
from wcapi.config import Settings


async def open_tokens(pilot) -> None:
    await settle(pilot)
    pilot.app.push_screen(TokensScreen())
    await settle(pilot)


def names(sim: SimServer) -> list[str]:
    return [u.username for u in tokens.users(sim.api_env)]


def digests(text: str) -> set[str]:
    return {part for part in text.split('"') if len(part) == 64}


async def test_table_lists_tokens(tmp_path: Path):
    app = AdminApp(SimServer(tmp_path))
    async with app.run_test(size=(100, 30)) as pilot:
        await open_tokens(pilot)
        assert app.screen.query_one("#tokens", DataTable).row_count == 3
        assert text_of(app, "#token-count") == "3 issued"


async def test_new_token_is_revealed_once_and_works(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        await open_tokens(pilot)
        await pilot.press("n")
        await pilot.pause()
        assert isinstance(app.screen, TokenForm)
        await pilot.click("#token-name")
        await pilot.press(*"carol")
        await pilot.click("#feature-MARKETS")
        await pilot.click("#token-save")
        await settle(pilot)
        assert isinstance(app.screen, TokenReveal)
        token = text_of(app, "#token-value")
        assert sim.restarts == [(API_UNIT,)]
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, TokenReveal)  # stays until confirmed
        await pilot.click("#token-done")
        await settle(pilot)
        assert isinstance(app.screen, TokensScreen)
    user = Settings(_env_file=sim.api_env).api_tokens[hash_token(token)]  # type: ignore[call-arg]
    assert user.username == "carol" and user.features == frozenset({"MARKETS"})
    assert token not in sim.api_env.read_text()


@pytest.mark.parametrize("name", ["", "has space", "a" * 65, "alice-frontend", "[bold]"])
async def test_bad_names_are_refused_in_the_form(tmp_path: Path, name: str):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        await open_tokens(pilot)
        await pilot.press("n")
        await pilot.pause()
        app.screen.query_one("#token-name", Input).value = name
        await pilot.click("#token-save")
        await settle(pilot)
        assert isinstance(app.screen, TokenForm)
        assert text_of(app, "#token-error") != ""
    assert sim.restarts == [] and len(names(sim)) == 3


async def test_form_follows_tokens_features(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(tokens, "FEATURES", (*tokens.FEATURES, "KILLS"))
    app = AdminApp(SimServer(tmp_path))
    async with app.run_test(size=(100, 30)) as pilot:
        await open_tokens(pilot)
        await pilot.press("n")
        await pilot.pause()
        assert app.screen.query("#feature-KILLS")
        assert "MCP market tools" in text_of(app, "#help-MARKETS")


async def test_change_access_keeps_the_token(tmp_path: Path):
    sim = SimServer(tmp_path)
    before = sim.api_env.read_text()
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        await open_tokens(pilot)
        await pilot.press("down", "enter")  # second row: bob-sheets
        await pilot.pause()
        await pilot.click("#feature-DOCTRINES")
        await pilot.click("#token-save")
        await settle(pilot)
    bob = next(u for u in tokens.users(sim.api_env) if u.username == "bob-sheets")
    assert bob.features == frozenset({"MARKETS", "DOCTRINES"})
    assert digests(sim.api_env.read_text()) == digests(before)


async def test_revoke_and_replace_confirm_by_name(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        await open_tokens(pilot)
        await pilot.press("x")
        await pilot.pause()
        assert "Revoke the token for alice-frontend?" in text_of(app, "#confirm-text")
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert names(sim) == ["bob-sheets", "status-page"]
        await pilot.press("p")
        await pilot.pause()
        assert "Replace the token for bob-sheets?" in text_of(app, "#confirm-text")
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert isinstance(app.screen, TokenReveal)


async def test_failed_health_offers_put_back(tmp_path: Path):
    sim = SimServer(tmp_path, Scenario(api_down_after_env_change=True))
    original = sim.api_env.read_text()
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        await open_tokens(pilot)
        await pilot.press("x")
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert app.screen.query_one("#result").has_class("failed")
        await pilot.click("#put-back")
        await settle(pilot)
        assert app.screen.query_one("#result").has_class("ok")
    assert sim.api_env.read_text() == original
```

- [ ] **Step 2: Run** `uv run pytest -q tests/test_admin_tokens.py` — fails on import.
- [ ] **Step 3: Implement `screens/tokens.py`** and the Home wiring.
- [ ] **Step 4: Run** — all pass.
- [ ] **Step 5: Commit** — `feat: API tokens screen`

### Task 10: Update screen

**Files:**
- Create: `src/wcapi/admin/screens/update.py`, `tests/test_admin_update.py`
- Modify: `src/wcapi/admin/screens/home.py` (menu entry and the `update`, `watch`, `rollback` notice actions)

**Interfaces:**
- Consumes: `UpdateSnapshot`, `progress`, `units_finished`, `units_failed`, `STEPS`, `service_file_changes`, `manual_steps`, `tool_changed`, `check_units`, `StepList`, `ResultPanel`, `ConfirmDialog`, `preload`.
- Produces: `UpdateScreen(mode: Literal["offer", "watch", "rollback"] = "offer")`.
  - Ids: `#update-range` (`a81d251 → 4c2e9f0`, or `a81d251 · up to date`), `#update-changes` (`"2 changes on GitHub"` and one `• subject` line each, `markup=False`), `#update-service-files` (`"This update also changes a service file: esi-api.service"`), `#update-manual` (heading `"Needs a one-time manual step"` and the paths), `#update-dirty`, `#update-now`, `#update-check` ("Check for a new version"), `#update-back`, `#steps` (`StepList(STEPS)`), `#show-details`, `#update-log` (hidden until Show details; the journal of `UPDATE_UNIT`, `ROLLBACK_UNIT`, `APPLY_UNIT` since the start), a `ResultPanel`, `#reopen`.
  - `offer`: `#update-now` is disabled when there is nothing pending or `git.dirty`; when dirty, `#update-dirty` reads `"The server's copy has local changes, so it can't be updated from here. Nothing was changed."`
  - Update now: confirm `"Update to <short sha>? " + API_PAUSE + " " + SYNC_PAUSE` (yes label "Update now"); then `preload()`, record `started_at = server.now()` and `start_head`, `server.start(UPDATE_UNIT)`, and poll every second: build an `UpdateSnapshot`, `steps.set_states((*progress(s), fifth))`. When `units_finished`, run `check_units(server, [SYNC_UNIT, API_UNIT], since=started_at)` as step 5. When `units_failed` or the health check fails, show the `ResultPanel` with `HealthResult(False, <sentence>, <last 15 lines of #update-log>)` and action `("put-back", "Put back previous version")` when `git.has_previous`. Failure sentences: `"The update stopped at: <step label>."`; health-check failures use the health summary.
  - Put back: confirm `"Put back the previous version? " + API_PAUSE + " " + SYNC_PAUSE`; same watch loop with `ROLLBACK_UNIT`; labels are the same five steps.
  - On success: `#result` reads `"Updated to <short sha>. "` + health summary (or `"Put back <short sha>. "` + summary). `#reopen` ("Reopen wcapi admin") appears when `tool_changed` was true for the installed range; pressing it calls `app.exit("reopen")`.
  - `watch`: no confirmation; attaches the watch loop to whichever of `UPDATE_UNIT` / `ROLLBACK_UNIT` is `activating` (or to `APPLY_UNIT` with the latest job), using `started_at = now - 1 hour` and `start_head = ""` (so the download step shows as done).
  - `rollback`: opens straight on the Put back confirmation.
  - Buttons are disabled while a job runs; Esc is ignored while a job runs.

- [ ] **Step 1: Write the failing tests** in `tests/test_admin_update.py`

```python
from pathlib import Path

from admin_util import settle, text_of
from wcapi.admin.app import AdminApp
from wcapi.admin.backend import ROLLBACK_UNIT, UPDATE_UNIT
from wcapi.admin.screens.update import UpdateScreen
from wcapi.admin.sim import Scenario, SimServer


async def open_update(pilot, mode: str = "offer") -> None:
    await settle(pilot)  # Home has fetched
    pilot.app.push_screen(UpdateScreen(mode))  # type: ignore[arg-type]
    await settle(pilot)


async def run_update(pilot) -> None:
    await pilot.click("#update-now")
    await pilot.pause()
    await pilot.click("#confirm-yes")
    await settle(pilot)


async def test_offer_lists_changes_and_service_file(tmp_path: Path):
    app = AdminApp(SimServer(tmp_path))
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        assert text_of(app, "#update-range").startswith("a81d251 → ")
        changes = text_of(app, "#update-changes")
        assert "2 changes on GitHub" in changes and "• feat: MCP server at /mcp" in changes
        assert "esi-api.service" in text_of(app, "#update-service-files")


async def test_good_update_finishes_all_steps_and_offers_reopen(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        await run_update(pilot)
        assert UPDATE_UNIT in sim.started
        assert all(line.startswith("✓") for line in text_of(app, "#steps").splitlines())
        assert text_of(app, "#result").startswith("Updated to ")
        assert app.screen.query_one("#reopen").display
        git = await sim.git()
        assert git.pending == ()


async def test_failed_step_offers_put_back_which_restores_the_version(tmp_path: Path):
    sim = SimServer(tmp_path, Scenario(fail_step="packages"))
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        await run_update(pilot)
        assert text_of(app, "#steps").splitlines()[1] == "✗ Install packages"
        assert "The update stopped at: Install packages." in text_of(app, "#result")
        await pilot.click("#put-back")
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert ROLLBACK_UNIT in sim.started
        assert text_of(app, "#result").startswith("Put back a81d251.")
        assert (await sim.git()).head.short == "a81d251"


async def test_failed_health_check_after_update_offers_put_back(tmp_path: Path):
    sim = SimServer(tmp_path, Scenario(api_down_after_update=True))
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        await run_update(pilot)
        assert text_of(app, "#steps").splitlines()[4].startswith("✗")
        assert app.screen.query_one("#put-back").display


async def test_dirty_checkout_blocks_the_update(tmp_path: Path):
    sim = SimServer(tmp_path)
    sim.dirty = True
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        assert app.screen.query_one("#update-now").disabled
        assert "local changes" in text_of(app, "#update-dirty")


async def test_commit_subject_with_markup_characters_is_shown_literally(tmp_path: Path):
    sim = SimServer(tmp_path)
    sim.pending_subjects = ["fix: handle [/] and [bold] in names"]
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        assert "• fix: handle [/] and [bold] in names" in text_of(app, "#update-changes")


async def test_manual_step_is_listed_but_does_not_block(tmp_path: Path):
    sim = SimServer(tmp_path)
    sim.extra_changed_paths = [("M", "deploy/Caddyfile")]
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_update(pilot)
        assert "deploy/Caddyfile" in text_of(app, "#update-manual")
        assert not app.screen.query_one("#update-now").disabled


async def test_watch_mode_attaches_to_a_running_update(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await settle(pilot)
        await sim.start(UPDATE_UNIT)
        await open_update(pilot, "watch")
        assert all(line.startswith("✓") for line in text_of(app, "#steps").splitlines())
```

- [ ] **Step 2: Run** `uv run pytest -q tests/test_admin_update.py` — fails on import.
- [ ] **Step 3: Implement `screens/update.py`** and the Home wiring.
- [ ] **Step 4: Run** — all pass.
- [ ] **Step 5: Commit** — `feat: Update screen with put-back and reopen`

### Task 11: Logs screen

**Files:**
- Create: `src/wcapi/admin/screens/logs.py`, `tests/test_admin_logs.py`
- Modify: `src/wcapi/admin/screens/home.py` (menu entry)

**Interfaces:**
- Consumes: `Server.journal`, `is_error`.
- Produces: `LogsScreen` with `#log-source` (`RadioSet`: `#source-api` "API", `#source-sync` "Data sync", `#source-updates` "Updates" — the last reads `FETCH_UNIT`, `UPDATE_UNIT`, `ROLLBACK_UNIT`, `APPLY_UNIT`), `#log-range` (`RadioSet`: `#range-15m` "Last 15 minutes" (default), `#range-1h` "Last hour", `#range-today` "Today" = since local midnight), `#log-errors` (`Switch`, "Errors only"), `#log-view` (`RichLog(markup=False, highlight=False, wrap=True)`), `#log-empty` (`"Nothing logged in this time range."`). Each line is `HH:MM:SS  message` in local time; lines where `is_error` use the `$error` color. Every 2 seconds it calls `journal(..., after=<last cursor>)` and appends; `RichLog` keeps following unless the owner has scrolled up. Changing any control reloads from scratch. A public method `async def reload(self) -> None` and `async def poll(self) -> None` so tests do not wait for the timer. Property `lines: list[str]` returns the plain text shown.

- [ ] **Step 1: Write the failing tests** in `tests/test_admin_logs.py`

```python
from pathlib import Path

from admin_util import settle, text_of
from wcapi.admin.app import AdminApp
from wcapi.admin.backend import API_UNIT, SYNC_UNIT
from wcapi.admin.screens.logs import LogsScreen
from wcapi.admin.sim import SimServer


async def open_logs(pilot) -> LogsScreen:
    await settle(pilot)
    screen = LogsScreen()
    pilot.app.push_screen(screen)
    await settle(pilot)
    return screen


async def test_source_and_errors_only_filter(tmp_path: Path):
    sim = SimServer(tmp_path)
    sim.log(API_UNIT, "INFO:     127.0.0.1 - GET /api/freshness 200")
    sim.log(API_UNIT, "ERROR:    Exception in ASGI application")
    sim.log(SYNC_UNIT, "INFO wcapi.sync: pull ok changed=True in 1.2s")
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        screen = await open_logs(pilot)
        assert any("GET /api/freshness" in ln for ln in screen.lines)
        assert not any("pull ok" in ln for ln in screen.lines)
        await pilot.click("#log-errors")
        await settle(pilot)
        assert [ln.split("  ", 1)[1] for ln in screen.lines] == [
            "ERROR:    Exception in ASGI application"
        ]
        await pilot.click("#source-sync")
        await settle(pilot)
        assert screen.lines == []
        assert app.screen.query_one("#log-empty").display


async def test_new_lines_are_appended_without_duplicates(tmp_path: Path):
    sim = SimServer(tmp_path)
    sim.log(API_UNIT, "first")
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        screen = await open_logs(pilot)
        count = len(screen.lines)
        await screen.poll()
        assert len(screen.lines) == count
        sim.log(API_UNIT, "second")
        await screen.poll()
        assert screen.lines[-1].endswith("second") and len(screen.lines) == count + 1


async def test_markup_characters_and_long_lines_do_not_break_the_view(tmp_path: Path):
    sim = SimServer(tmp_path)
    sim.log(API_UNIT, "weird [/] [bold] line " + "x" * 400)
    app = AdminApp(sim)
    async with app.run_test(size=(80, 24)) as pilot:
        screen = await open_logs(pilot)
        assert any("weird [/] [bold] line" in ln for ln in screen.lines)
```

- [ ] **Step 2: Run** `uv run pytest -q tests/test_admin_logs.py` — fails on import.
- [ ] **Step 3: Implement `screens/logs.py`** and the Home wiring.
- [ ] **Step 4: Run** — all pass.
- [ ] **Step 5: Commit** — `feat: Logs screen`

### Task 12: Settings screen

**Files:**
- Create: `src/wcapi/admin/screens/settings.py`, `tests/test_admin_settings_screen.py`
- Modify: `src/wcapi/admin/screens/home.py` (menu entry)

**Interfaces:**
- Consumes: `admin.settings` (Task 6), `apply_and_check`, `put_back`, `ConfirmDialog`, `ResultPanel`, `PLAIN_NAMES`.
- Produces: `SettingsScreen` with `#interval` (`Input`, `type="integer"`), `#turso-url` (text plus `(shown only)`), `#credential-state` (`set` / `not set`), `#credential-replace` (button; reveals `#credential`, an `Input(password=True)`), `#origins-mode` (`RadioSet`: `#origins-any` "Any website", `#origins-only` "Only these:"), `#origins` (`Input`, enabled only with `#origins-only`), `#settings-error`, `#settings-save`, `#settings-back`, a `ResultPanel`.
  - Save: parse every field; the first `SettingsError` goes to `#settings-error` and nothing is written. No edits → `#settings-error` reads `"Nothing was changed."`. Otherwise confirm with `"Save and restart <names>? "` plus `API_PAUSE` and/or `SYNC_PAUSE` for the affected services (names from `PLAIN_NAMES`, joined with " and "; yes label "Save"), then `apply_and_check(server, files, units, lambda: settings.write(edits))` with `files`/`units` de-duplicated in the order sync, API.
  - Success: `#result` shows the health summary; the screen reloads its view and clears and hides `#credential`.
  - Failure: `ResultPanel` with action `("put-back", "Put back previous settings")` → `put_back(server, files, units)`, then reload.
  - The credential value is never written to any widget other than `#credential`, and `#credential` is emptied after every save attempt.

- [ ] **Step 1: Write the failing tests** in `tests/test_admin_settings_screen.py`

```python
from pathlib import Path

from textual.widgets import Input, RadioButton

from admin_util import settle, text_of
from wcapi import envfile
from wcapi.admin.app import AdminApp
from wcapi.admin.backend import API_UNIT, SYNC_UNIT
from wcapi.admin.screens.settings import SettingsScreen
from wcapi.admin.sim import Scenario, SimServer


async def open_settings(pilot) -> None:
    await settle(pilot)
    pilot.app.push_screen(SettingsScreen())
    await settle(pilot)


def value(path: Path, key: str) -> str | None:
    return envfile.get_value(envfile.read_lines(path), key)


async def test_shows_current_values_without_the_credential(tmp_path: Path):
    sim = SimServer(tmp_path)
    secret = value(sim.sync_env, "WCAPI_TURSO_AUTH_TOKEN")
    assert secret
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_settings(pilot)
        assert app.screen.query_one("#interval", Input).value == "5"
        assert "libsql://wcmkt-demo.turso.io" in text_of(app, "#turso-url")
        assert text_of(app, "#credential-state") == "set"
        assert app.screen.query_one("#origins-any", RadioButton).value is True
        shown = " ".join(str(w.render()) for w in app.screen.query("Static, Label"))
        assert secret not in shown


async def test_interval_change_restarts_only_the_data_sync(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_settings(pilot)
        app.screen.query_one("#interval", Input).value = "10"
        await pilot.click("#settings-save")
        await pilot.pause()
        assert "Save and restart Data sync?" in text_of(app, "#confirm-text")
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert sim.restarts == [(SYNC_UNIT,)]
        assert app.screen.query_one("#result").has_class("ok")
    assert value(sim.sync_env, "WCAPI_SYNC_INTERVAL_MINUTES") == "10"


async def test_invalid_input_writes_nothing(tmp_path: Path):
    sim = SimServer(tmp_path)
    before = (sim.api_env.read_text(), sim.sync_env.read_text())
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_settings(pilot)
        app.screen.query_one("#interval", Input).value = "0"
        await pilot.click("#settings-save")
        await settle(pilot)
        assert "1 to 1440" in text_of(app, "#settings-error")
        app.screen.query_one("#interval", Input).value = "5"
        await pilot.click("#origins-only")
        app.screen.query_one("#origins", Input).value = "http://insecure.example"
        await pilot.click("#settings-save")
        await settle(pilot)
        assert "https://example.com" in text_of(app, "#settings-error")
    assert (sim.api_env.read_text(), sim.sync_env.read_text()) == before
    assert sim.restarts == []


async def test_credential_is_replaced_and_never_shown(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_settings(pilot)
        await pilot.click("#credential-replace")
        await pilot.pause()
        field = app.screen.query_one("#credential", Input)
        assert field.password is True
        field.value = "brand-new-secret"
        await pilot.click("#settings-save")
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert app.screen.query_one("#credential", Input).value == ""
        shown = " ".join(str(w.render()) for w in app.screen.query("Static, Label"))
        assert "brand-new-secret" not in shown
    assert value(sim.sync_env, "WCAPI_TURSO_AUTH_TOKEN") == "brand-new-secret"


async def test_origins_change_with_failed_health_can_be_put_back(tmp_path: Path):
    sim = SimServer(tmp_path, Scenario(api_down_after_env_change=True))
    original = sim.api_env.read_text()
    app = AdminApp(sim)
    async with app.run_test(size=(100, 34)) as pilot:
        await open_settings(pilot)
        await pilot.click("#origins-only")
        app.screen.query_one("#origins", Input).value = "https://a.example"
        await pilot.click("#settings-save")
        await pilot.pause()
        await pilot.click("#confirm-yes")
        await settle(pilot)
        assert sim.restarts == [(API_UNIT,)]
        assert app.screen.query_one("#result").has_class("failed")
        await pilot.click("#put-back")
        await settle(pilot)
        assert app.screen.query_one("#origins-any", RadioButton).value is True
    assert sim.api_env.read_text() == original
```

- [ ] **Step 2: Run** `uv run pytest -q tests/test_admin_settings_screen.py` — fails on import.
- [ ] **Step 3: Implement `screens/settings.py`** and the Home wiring. After this task no menu entry shows "Not built yet"; delete that code path.
- [ ] **Step 4: Run** — all pass. Run `uv run wcapi-admin --demo` and walk every screen once; then `--scenario update-fails` and `--scenario health-fails`.
- [ ] **Step 5: Commit** — `feat: Settings screen`

### Task 13: The real server

**Files:**
- Create: `src/wcapi/admin/real.py`, `tests/test_admin_real.py`
- Modify: `src/wcapi/admin/app.py` (`main` without `--demo` uses `RealServer()`)

**Interfaces:**
- Consumes: `backend.py`.
- Produces:

```python
@dataclass(frozen=True)
class Completed:
    code: int
    out: str
    err: str

Runner = Callable[[Sequence[str]], Awaitable[Completed]]
async def run_command(argv: Sequence[str]) -> Completed   # asyncio.create_subprocess_exec, 60 s timeout

def parse_unit(text: str) -> UnitState
def parse_journal(text: str) -> list[LogLine]
def parse_commits(text: str) -> tuple[Commit, ...]            # lines of "<sha>\x00<subject>"
def parse_name_status(text: str) -> tuple[tuple[str, str], ...]

class RealServer:   # implements Server
    def __init__(self, *, app_dir: Path = Path("/opt/esi-api/app"),
                 env_dir: Path = Path("/etc/wcapi"), run: Runner = run_command,
                 api_url: str = "http://127.0.0.1:8000/api/freshness"): ...
```

  Exact commands:

  | Method | argv |
  |---|---|
  | `unit(name)` | `systemctl show <name> --timestamp=unix -p ActiveState,Result,ActiveEnterTimestamp,InactiveEnterTimestamp` |
  | `start(unit)` | `systemctl --no-ask-password --no-block start <unit>` |
  | `restart(units)` | `systemctl --no-ask-password restart <units…>` |
  | `journal(...)` | `journalctl --no-pager -o json -n <limit>` + `-u <unit>` per unit + `--since @<epoch>` when `since` + `--after-cursor <cursor>` when `after` |
  | `last_line(unit, text)` | `journalctl --no-pager -o json -n 1 -u <unit> --grep <re.escape(text)>` |
  | `git()` | with prefix `git -C <app_dir>`: `log -1 --format=%H%x00%s HEAD`; `log -1 --format=%H%x00%s origin/main`; `log --reverse --format=%H%x00%s HEAD..origin/main`; `diff --name-status HEAD origin/main`; `diff --quiet HEAD` (exit 1 = dirty); `rev-parse --verify --quiet refs/wcapi/previous` |

  - `start`/`restart` with a non-zero exit: `NotPermitted` when stderr contains `Interactive authentication required` or `Access denied`; otherwise `ServerError("The server refused the request.", stderr)`.
  - `parse_unit`: `@<epoch>` → UTC datetime; empty → `None`; a missing `Result` → `"success"`.
  - `parse_journal`: one JSON object per line; skip lines that are not JSON. `at` from `__REALTIME_TIMESTAMP` (microseconds); `unit` from `UNIT`, else `_SYSTEMD_UNIT`, else `""`; `message` from `MESSAGE`, decoding a list of byte values as UTF-8 with `errors="replace"`, `None` → `""`; `priority` from `PRIORITY`, else 6; `cursor` from `__CURSOR`.
  - `git().fetched_at`: modification time of `<app_dir>/.git/FETCH_HEAD`, else `None`. `has_previous`: the ref exists and is not `head.sha`. A failed `origin/main` lookup gives `remote=None`, `pending=()`, `changed_paths=()`.
  - `api_status()`: `urllib.request.urlopen(api_url, timeout=3)` in `asyncio.to_thread`; return the status, `HTTPError.code`, or `None` for any `OSError`.
  - `preflight()`: `settings_writable = os.access(env_dir, os.W_OK)`; `journal_readable` = `journalctl --no-pager -n 1 -u esi-api.service -o json` exits 0 and stderr does not contain `insufficient permissions`; `git_readable` = `git -C <app_dir> rev-parse HEAD` exits 0; `in_group` = current user name in `grp.getgrnam("wcapi-admin").gr_mem` (`KeyError` → `False`); `session_has_group` = that gid in `os.getgroups()`.
  - `now()`: `datetime.now(UTC).replace(microsecond=0)`. `sleep`: `asyncio.sleep`. `host`: `socket.gethostname()`. `api_env` / `sync_env`: `env_dir / "esi-api.env"`, `env_dir / "wcapi-sync.env"`.

- [ ] **Step 1: Write the failing tests** in `tests/test_admin_real.py`

```python
import json
import os
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from wcapi.admin.backend import NotPermitted, ServerError
from wcapi.admin.real import (
    Completed, RealServer, parse_commits, parse_journal, parse_name_status, parse_unit,
)


def test_parse_unit():
    text = (
        "ActiveState=active\nResult=success\nActiveEnterTimestamp=@1796518790\n"
        "InactiveEnterTimestamp=\n"
    )
    state = parse_unit(text)
    assert state.active_state == "active" and state.result == "success"
    assert state.active_since == datetime.fromtimestamp(1796518790, UTC)
    assert state.finished_at is None


def test_parse_journal_handles_binary_messages_and_junk():
    lines = [
        json.dumps({"__REALTIME_TIMESTAMP": "1796518790000000", "MESSAGE": "pull ok",
                    "_SYSTEMD_UNIT": "wcapi-sync.service", "PRIORITY": "6", "__CURSOR": "c1"}),
        "not json",
        json.dumps({"__REALTIME_TIMESTAMP": "1796518791000000", "MESSAGE": [104, 105, 255],
                    "UNIT": "wcapi-update.service", "_SYSTEMD_UNIT": "init.scope",
                    "__CURSOR": "c2"}),
    ]
    first, second = parse_journal("\n".join(lines))
    assert (first.unit, first.message, first.priority, first.cursor) == (
        "wcapi-sync.service", "pull ok", 6, "c1",
    )
    assert second.unit == "wcapi-update.service" and second.message == "hi�"
    assert second.priority == 6


def test_parse_commits_and_name_status():
    sha = "a" * 40
    assert parse_commits(f"{sha}\x00feat: x\x00with nul\n")[0].subject == "feat: x\x00with nul"
    assert parse_commits("") == ()
    assert parse_name_status("M\tdeploy/a.service\nA\tsrc/x.py\nR100\told\tnew\n") == (
        ("M", "deploy/a.service"), ("A", "src/x.py"), ("R", "new"),
    )


class FakeRun:
    def __init__(self, replies: dict[str, Completed]):
        self.replies, self.calls = replies, []

    async def __call__(self, argv: Sequence[str]) -> Completed:
        self.calls.append(list(argv))
        for needle, reply in self.replies.items():
            if needle in " ".join(argv):
                return reply
        return Completed(0, "", "")


async def test_restart_command_and_refusal(tmp_path: Path):
    run = FakeRun({})
    server = RealServer(app_dir=tmp_path, env_dir=tmp_path, run=run)
    await server.restart(["wcapi-sync.service", "esi-api.service"])
    assert run.calls == [
        ["systemctl", "--no-ask-password", "restart", "wcapi-sync.service", "esi-api.service"]
    ]
    refused = FakeRun({"restart": Completed(1, "", "Failed: Interactive authentication required.")})
    with pytest.raises(NotPermitted):
        await RealServer(app_dir=tmp_path, env_dir=tmp_path, run=refused).restart(["esi-api.service"])
    broken = FakeRun({"start": Completed(5, "", "Unit wcapi-update.service not found.")})
    with pytest.raises(ServerError) as info:
        await RealServer(app_dir=tmp_path, env_dir=tmp_path, run=broken).start("wcapi-update.service")
    assert "not found" in info.value.details


async def test_start_does_not_block_and_never_prompts(tmp_path: Path):
    run = FakeRun({})
    await RealServer(app_dir=tmp_path, env_dir=tmp_path, run=run).start("wcapi-update.service")
    assert run.calls == [
        ["systemctl", "--no-ask-password", "--no-block", "start", "wcapi-update.service"]
    ]


async def test_journal_arguments(tmp_path: Path):
    run = FakeRun({})
    server = RealServer(app_dir=tmp_path, env_dir=tmp_path, run=run)
    await server.journal(["a.service", "b.service"], since=datetime.fromtimestamp(100, UTC),
                         after="cur", limit=50)
    assert run.calls[0] == ["journalctl", "--no-pager", "-o", "json", "-n", "50", "-u", "a.service",
                            "-u", "b.service", "--since", "@100", "--after-cursor", "cur"]


async def test_git_state(tmp_path: Path):
    head, remote = "a" * 40, "b" * 40
    run = FakeRun({
        "log -1 --format=%H%x00%s HEAD": Completed(0, f"{head}\x00old\n", ""),
        "log -1 --format=%H%x00%s origin/main": Completed(0, f"{remote}\x00new\n", ""),
        "log --reverse": Completed(0, f"{remote}\x00new\n", ""),
        "diff --name-status": Completed(0, "M\tdeploy/esi-api.service\n", ""),
        "diff --quiet": Completed(1, "", ""),
        "refs/wcapi/previous": Completed(1, "", ""),
    })
    git = await RealServer(app_dir=tmp_path, env_dir=tmp_path, run=run).git()
    assert git.head.subject == "old" and git.remote and git.remote.sha == remote
    assert [c.subject for c in git.pending] == ["new"]
    assert git.changed_paths == (("M", "deploy/esi-api.service"),)
    assert git.dirty and not git.has_previous and git.fetched_at is None


async def test_api_status_none_when_nothing_listens(tmp_path: Path):
    server = RealServer(app_dir=tmp_path, env_dir=tmp_path, run=FakeRun({}),
                        api_url="http://127.0.0.1:9/api/freshness")
    assert await server.api_status() is None


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
async def test_preflight_reports_unwritable_settings(tmp_path: Path):
    locked = tmp_path / "etc"
    locked.mkdir(mode=0o500)
    pre = await RealServer(app_dir=tmp_path, env_dir=locked, run=FakeRun({})).preflight()
    assert pre.settings_writable is False and pre.journal_readable and pre.git_readable
```

- [ ] **Step 2: Run** `uv run pytest -q tests/test_admin_real.py` — fails on import.
- [ ] **Step 3: Implement `real.py`**; switch `main` to `RealServer()` when `--demo`/`--scenario` are absent and delete the "only --demo works" branch.
- [ ] **Step 4: Run** — all pass; `uv run pyright` confirms `RealServer` is assignable to `Server` (same `TYPE_CHECKING` check as `sim.py`).
- [ ] **Step 5: Commit** — `feat: real server backend for wcapi admin`

### Task 14: Units, polkit rule, service-file paths and the CI check

**Files:**
- Create: `deploy/wcapi-fetch.service`, `deploy/wcapi-update.service`, `deploy/wcapi-rollback.service`, `deploy/wcapi-apply.service`, `deploy/48-wcapi-admin.rules`, `deploy/verify-units.sh` (mode 755), `tests/test_deploy.py`
- Modify: `deploy/esi-api.service`, `deploy/wcapi-sync.service` (`EnvironmentFile=` lines → `/etc/wcapi/esi-api.env`, `/etc/wcapi/wcapi-sync.env`), `deploy/esi-api.env.example`, `deploy/wcapi-sync.env.example` (first comment line: `Copy to /etc/wcapi/<name> (root:wcapi-admin, mode 660).`), `.github/workflows/ci.yml` (add `- run: deploy/verify-units.sh` after pytest)

**Interfaces:**
- Produces the exact file contents below. `wcapi-setup.sh` (Task 15) installs them.

`deploy/wcapi-fetch.service`:

```ini
[Unit]
Description=wcapi admin: check GitHub for a new version

[Service]
Type=oneshot
User=api
Group=api
WorkingDirectory=/opt/esi-api/app
ExecStart=/usr/bin/git fetch --quiet origin main
TimeoutStartSec=60
UMask=0027
ProtectSystem=strict
ReadWritePaths=/opt/esi-api
ProtectHome=true
PrivateTmp=true
NoNewPrivileges=true
```

`deploy/wcapi-update.service` — same `[Service]` hardening block (`UMask` through `NoNewPrivileges`), and:

```ini
[Unit]
Description=wcapi admin: update to the latest version on GitHub main
OnSuccess=wcapi-apply.service

[Service]
Type=oneshot
User=api
Group=api
WorkingDirectory=/opt/esi-api/app
Environment=UV_PYTHON_INSTALL_DIR=/opt/esi-api/python UV_PYTHON_PREFERENCE=only-managed
# Stops here if tracked files were edited on the server: the update never discards them.
ExecStart=/usr/bin/git diff --quiet HEAD
ExecStart=/usr/bin/git fetch --quiet origin main
ExecStart=/usr/bin/git update-ref refs/wcapi/previous HEAD
ExecStart=/usr/bin/git merge --ff-only origin/main
ExecStart=/usr/local/bin/uv sync --frozen --no-dev --compile-bytecode
TimeoutStartSec=600
```

`deploy/wcapi-rollback.service` — as `wcapi-update.service` with `Description=wcapi admin: put back the previous version` and these `ExecStart=` lines in place of the five above:

```ini
ExecStart=/usr/bin/git rev-parse --verify --quiet refs/wcapi/previous
# --keep refuses, instead of discarding, if a locally edited file would be overwritten.
ExecStart=/usr/bin/git reset --keep refs/wcapi/previous
ExecStart=/usr/local/bin/uv sync --frozen --no-dev --compile-bytecode
```

`deploy/wcapi-apply.service`:

```ini
[Unit]
Description=wcapi admin: install service files and restart the services

# Runs as root. Started only by systemd, through OnSuccess= of wcapi-update and wcapi-rollback;
# the polkit rule does not let anyone start it directly. Fixed commands only.
[Service]
Type=oneshot
ExecStart=/usr/bin/find /opt/esi-api/app/deploy -maxdepth 1 -name "*.service" -exec /usr/bin/install -m 644 -o root -g root -t /etc/systemd/system {} +
ExecStart=/usr/bin/systemctl daemon-reload
ExecStart=/usr/bin/systemctl restart wcapi-sync.service esi-api.service
TimeoutStartSec=120
```

`deploy/48-wcapi-admin.rules`:

```javascript
// Installed as /etc/polkit-1/rules.d/48-wcapi-admin.rules by deploy/wcapi-setup.sh.
// Lets members of group wcapi-admin run the wcapi-admin jobs without a password:
// start or restart the two services, and start three fixed one-shot jobs. Nothing else.
polkit.addRule(function (action, subject) {
    if (action.id !== "org.freedesktop.systemd1.manage-units" ||
        !subject.isInGroup("wcapi-admin")) {
        return polkit.Result.NOT_HANDLED;
    }
    var unit = action.lookup("unit");
    var verb = action.lookup("verb");
    var services = ["esi-api.service", "wcapi-sync.service"];
    var jobs = ["wcapi-fetch.service", "wcapi-update.service", "wcapi-rollback.service"];
    if (services.indexOf(unit) >= 0 && (verb === "start" || verb === "restart")) {
        return polkit.Result.YES;
    }
    if (jobs.indexOf(unit) >= 0 && verb === "start") {
        return polkit.Result.YES;
    }
    return polkit.Result.NOT_HANDLED;
});
```

`deploy/verify-units.sh` (bash, `set -euo pipefail`): make a temporary directory `R`; copy `deploy/*.service` to `R/etc/systemd/system/`; for every absolute path that follows `ExecStart=` or `-exec ` in those files, create an empty executable file at `R<path>`; run `systemd-analyze verify --root="$R"` on every unit name; remove `R` on exit. Exit status is `systemd-analyze`'s. Verified on this workstation (systemd 262): with the stub files the two existing units pass with exit 0, and without them they fail with exit 1.

- [ ] **Step 1: Write the failing tests** in `tests/test_deploy.py`

```python
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from wcapi import tokens
from wcapi.admin import backend

DEPLOY = Path(__file__).parent.parent / "deploy"
ONE_SHOTS = ["wcapi-fetch", "wcapi-update", "wcapi-rollback", "wcapi-apply"]


def unit(name: str) -> str:
    return (DEPLOY / f"{name}.service").read_text()


def test_services_read_settings_from_etc_wcapi():
    assert re.findall(r"^EnvironmentFile=(.*)$", unit("esi-api"), re.M) == ["/etc/wcapi/esi-api.env"]
    assert re.findall(r"^EnvironmentFile=(.*)$", unit("wcapi-sync"), re.M) == [
        "/etc/wcapi/esi-api.env", "/etc/wcapi/wcapi-sync.env",
    ]
    assert tokens.DEFAULT_ENV_FILE == Path("/etc/wcapi/esi-api.env")


@pytest.mark.parametrize("name", ONE_SHOTS)
def test_one_shots_have_a_timeout_and_take_no_parameters(name: str):
    text = unit(name)
    assert "Type=oneshot" in text and re.search(r"^TimeoutStartSec=\d+$", text, re.M)
    assert "%" not in text and "@" not in name
    assert "[Install]" not in text  # never enabled; only started on request


def test_only_apply_runs_as_root_and_only_systemd_starts_it():
    for name in ["wcapi-fetch", "wcapi-update", "wcapi-rollback"]:
        assert "User=api" in unit(name)
    assert "User=" not in unit("wcapi-apply")
    for name in ["wcapi-update", "wcapi-rollback"]:
        assert "OnSuccess=wcapi-apply.service" in unit(name)
    assert "wcapi-apply" not in (DEPLOY / "48-wcapi-admin.rules").read_text()


def test_apply_uses_fixed_commands_only():
    commands = re.findall(r"^ExecStart=(\S+)", unit("wcapi-apply"), re.M)
    assert commands == ["/usr/bin/find", "/usr/bin/systemctl", "/usr/bin/systemctl"]
    assert "/bin/sh" not in unit("wcapi-apply") and "bash" not in unit("wcapi-apply")


def test_update_never_discards_local_changes():
    text = unit("wcapi-update") + unit("wcapi-rollback")
    assert "--hard" not in text and "clean" not in text and "--ff-only" in text


def test_polkit_rule_names_exactly_the_units_the_tool_uses():
    rule = (DEPLOY / "48-wcapi-admin.rules").read_text()
    assert set(re.findall(r'"([\w-]+\.service)"', rule)) == {
        backend.API_UNIT, backend.SYNC_UNIT, backend.FETCH_UNIT, backend.UPDATE_UNIT,
        backend.ROLLBACK_UNIT,
    }
    assert set(re.findall(r'verb === "(\w+)"', rule)) == {"start", "restart"}
    assert 'subject.isInGroup("wcapi-admin")' in rule
    assert "polkit.Result.NO" not in rule.replace("NOT_HANDLED", "")


@pytest.mark.skipif(shutil.which("systemd-analyze") is None, reason="needs systemd-analyze")
def test_units_pass_systemd_analyze_verify():
    done = subprocess.run([str(DEPLOY / "verify-units.sh")], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
```

- [ ] **Step 2: Run** `uv run pytest -q tests/test_deploy.py` — fails (files missing).
- [ ] **Step 3: Create and modify the files** listed above.
- [ ] **Step 4: Run** `uv run pytest -q tests/test_deploy.py` and `deploy/verify-units.sh` — pass, exit 0.
- [ ] **Step 5: Commit** — `feat: one-shot units, polkit rule and settings in /etc/wcapi`

### Task 15: Setup script and workstation launcher

**Files:**
- Create: `deploy/wcapi-setup.sh` (bash, mode 755), `deploy/wcapi-admin-launcher.sh` (POSIX sh, mode 755), `tests/test_deploy_scripts.py`

**Interfaces:**
- Consumes: the files from Task 14.
- Produces `deploy/wcapi-setup.sh [--undo] [--user NAME]` (default user: `$SUDO_USER`, else `orthel`). It refuses to run unless `id -u` is 0, with `"Run this with sudo."`. `set -euo pipefail`; every step prints one plain line; every step is safe to repeat. Constants at the top: `APP=/opt/esi-api/app`, `ETC=/etc/wcapi`, `UNITS=/etc/systemd/system`, `BACKUP=$ETC/setup-backup`, `RULE=/etc/polkit-1/rules.d/48-wcapi-admin.rules`, `LINK=/usr/local/bin/wcapi-admin`.

  Install mode, in this order:
  1. `cd /`. Pull and install packages as `api`: `sudo -u api -H git -C "$APP" pull --ff-only`, then the `uv sync` command from `deploy/README.md` "Updating".
  2. `groupadd -f wcapi-admin`; `usermod -aG wcapi-admin "$USER_NAME"`.
  3. `install -d -o root -g wcapi-admin -m 2770 "$ETC"`; `install -d -o root -g root -m 700 "$BACKUP"`.
  4. For each of `esi-api.env`, `wcapi-sync.env`: if `/etc/<name>` exists and `$ETC/<name>` does not, `mv` it; then `chown root:wcapi-admin` and `chmod 660` on `$ETC/<name>`. If neither exists, stop with `"Can't find /etc/<name>. Is this the API server?"`.
  5. For each of `esi-api.service`, `wcapi-sync.service`: if `$BACKUP/<name>` does not exist, copy the installed `$UNITS/<name>` there.
  6. `install -m 644 -o root -g root -t "$UNITS" "$APP"/deploy/*.service`; `install -m 644 -o root -g root "$APP/deploy/48-wcapi-admin.rules" "$RULE"`.
  7. `git config --system --get-all safe.directory | grep -qxF "$APP" || git config --system --add safe.directory "$APP"`.
  8. `ln -sfn "$APP/.venv/bin/wcapi-admin" "$LINK"`.
  9. `systemctl daemon-reload`; `systemctl restart wcapi-sync.service esi-api.service`; wait up to 30 s for both to be `active` (`systemctl is-active --quiet`), else print the last 20 journal lines of the one that is not and exit 1.
  10. Print: `Setup is complete. Disconnect and reconnect, then run: wcapi-admin`.

  Undo mode: stop if `$BACKUP/esi-api.service` is missing (`"Nothing to undo."`). Move both settings files back to `/etc/<name>` with `root:root` mode 600; copy the two backed-up service files to `$UNITS`; remove the four `wcapi-*` one-shot unit files from `$UNITS`, `$RULE` and `$LINK`; `daemon-reload`; restart both services with the same 30-second check; remove `$BACKUP`, then `rmdir "$ETC"` if empty (leave it, with a message, if `.bak` files remain). It leaves the group, the `safe.directory` entry and the checkout version as they are, and says so.

- Produces `deploy/wcapi-admin-launcher.sh`, installed on the workstation as `~/.local/bin/wcapi-admin`:
  - Host: `${WCAPI_ADMIN_HOST:-orthel@2.28.108.214}`.
  - No argument, or any argument other than `--rescue`: `ssh -t "$HOST" env TERM=xterm-256color /usr/local/bin/wcapi-admin "$@"`. If `ssh` exits 255, print `Could not connect to the server. Check your network connection and try again.` and exit 1.
  - `--rescue`: print `Put back the previous version and restart? [y/N] ` and read one line; anything but `y`/`Y` prints `Nothing was changed.` and exits 0. Otherwise run over `ssh "$HOST"` the fixed command `systemctl --no-ask-password start wcapi-rollback.service && sleep 2 && while systemctl is-active --quiet wcapi-apply.service; do sleep 1; done; systemctl is-active esi-api.service wcapi-sync.service`. If the output is two lines `active`, print `Done. The API and the data sync are running.`; otherwise print `The previous version could not be put back. Ask for help; the services may be stopped.` and exit 1.
  - No bash-only syntax; it must run under `dash` and macOS `/bin/sh`.

- [ ] **Step 1: Write the failing tests** in `tests/test_deploy_scripts.py`

```python
import os
import shutil
import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).parent.parent / "deploy"
LAUNCHER = DEPLOY / "wcapi-admin-launcher.sh"
SETUP = DEPLOY / "wcapi-setup.sh"

FAKE_SSH = """#!/bin/sh
printf '%s\\n' "$@" > "$SSH_LOG"
[ -n "$SSH_OUT" ] && printf '%s\\n' "$SSH_OUT"
exit "${SSH_EXIT:-0}"
"""


@pytest.fixture
def fake_ssh(tmp_path: Path) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "ssh").write_text(FAKE_SSH)
    (bin_dir / "ssh").chmod(0o755)
    return {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "SSH_LOG": str(tmp_path / "ssh.log"), "SSH_OUT": "", "SSH_EXIT": "0"}


def launch(env: dict[str, str], *args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(["sh", str(LAUNCHER), *args], env=env, input=stdin,
                          capture_output=True, text=True)


def test_scripts_parse():
    assert subprocess.run(["bash", "-n", str(SETUP)]).returncode == 0
    assert subprocess.run(["sh", "-n", str(LAUNCHER)]).returncode == 0
    assert os.access(SETUP, os.X_OK) and os.access(LAUNCHER, os.X_OK)


@pytest.mark.skipif(shutil.which("dash") is None, reason="needs dash")
def test_launcher_is_posix_sh():
    assert subprocess.run(["dash", "-n", str(LAUNCHER)]).returncode == 0


def test_launcher_opens_the_tool_with_a_known_terminal_type(fake_ssh: dict[str, str]):
    done = launch(fake_ssh)
    assert done.returncode == 0
    assert Path(fake_ssh["SSH_LOG"]).read_text().split("\n")[:5] == [
        "-t", "orthel@2.28.108.214", "env", "TERM=xterm-256color", "/usr/local/bin/wcapi-admin",
    ]


def test_launcher_host_override_and_connection_failure(fake_ssh: dict[str, str]):
    done = launch({**fake_ssh, "WCAPI_ADMIN_HOST": "me@example.test", "SSH_EXIT": "255"})
    assert done.returncode == 1
    assert "Could not connect to the server." in done.stdout + done.stderr
    assert "me@example.test" in Path(fake_ssh["SSH_LOG"]).read_text()


def test_rescue_asks_first_and_defaults_to_no(fake_ssh: dict[str, str]):
    done = launch(fake_ssh, "--rescue", stdin="\n")
    assert done.returncode == 0 and "Nothing was changed." in done.stdout
    assert not Path(fake_ssh["SSH_LOG"]).exists()


def test_rescue_starts_the_rollback_and_reports(fake_ssh: dict[str, str]):
    done = launch({**fake_ssh, "SSH_OUT": "active\nactive"}, "--rescue", stdin="y\n")
    assert done.returncode == 0
    assert "Done. The API and the data sync are running." in done.stdout
    sent = Path(fake_ssh["SSH_LOG"]).read_text()
    assert "systemctl --no-ask-password start wcapi-rollback.service" in sent
    failed = launch({**fake_ssh, "SSH_OUT": "active\nfailed"}, "--rescue", stdin="y\n")
    assert failed.returncode == 1 and "could not be put back" in failed.stdout


def test_setup_refuses_without_root():
    if os.geteuid() == 0:
        pytest.skip("running as root")
    done = subprocess.run(["bash", str(SETUP)], capture_output=True, text=True)
    assert done.returncode != 0 and "Run this with sudo." in done.stdout + done.stderr


def test_setup_never_uses_destructive_git_or_chmod_777():
    text = SETUP.read_text()
    for banned in ["reset --hard", "git clean", "chmod 777", "chmod -R", "NOPASSWD"]:
        assert banned not in text
```

- [ ] **Step 2: Run** `uv run pytest -q tests/test_deploy_scripts.py` — fails (files missing).
- [ ] **Step 3: Write both scripts** from the step lists above.
- [ ] **Step 4: Run** — all pass. If `shellcheck` is installed, `shellcheck deploy/*.sh` prints nothing.
- [ ] **Step 5: Commit** — `feat: one-time setup script with undo, and workstation launcher`

### Task 16: Documentation

**Files:**
- Modify: `README.md`, `deploy/README.md`

No test cycle; the deliverable is checked by reading.

- [ ] **Step 1: `README.md`.** Add a section "Managing the server" directly before "Settings": what `wcapi-admin` is, how to open it (`wcapi-admin` on the workstation), the five menu entries with one line each, `wcapi-admin --rescue`, and `uv run wcapi-admin --demo` for trying it locally. Rewrite the "API tokens" section so the tool is the first way described and `wcapi-token` (including `set-features` and `replace`, no `sudo`, path `/etc/wcapi/esi-api.env`) is under a short "Without the tool" heading. In the "MCP server" section nothing changes.
- [ ] **Step 2: `deploy/README.md`.**
  - Layout table: replace the two `/etc/*.env` rows with `/etc/wcapi/esi-api.env` and `/etc/wcapi/wcapi-sync.env` (`root:wcapi-admin`, mode 660, directory mode 2770).
  - "First deploy" step 5 installs the examples into `/etc/wcapi/` with those owners and modes; step 6 installs `deploy/*.service`; add step 9 "Admin tool": `sudo /opt/esi-api/app/deploy/wcapi-setup.sh`, then reconnect.
  - New section "Managing the server with wcapi-admin" before "API tokens": the permission table from the spec, the launcher install (`install -m 755 deploy/wcapi-admin-launcher.sh ~/.local/bin/wcapi-admin`), `--rescue`, `wcapi-setup.sh --undo`.
  - New subsection "What this access allows", with the spec's four consequences and decision 6 from this plan's "Decisions this plan adds to the spec".
  - "Updating": the first line reads "Use wcapi-admin → Update. **If this server has not run `deploy/wcapi-setup.sh` yet, do not use the commands below; run the setup script, which performs the first rollout.**" The old three commands move under "Without the tool" and gain `sudo install … deploy/*.service` + `daemon-reload` as an explicit step.
  - "API tokens" points at the tool first.
  - A "Manual checklist after setup" section: one line per job in the spec's scope table, to be walked as `orthel` in a fresh session with `/etc/sudoers.d/90-orthel-nopasswd` temporarily renamed.
- [ ] **Step 3: Check** that no remaining text in either file says `/etc/esi-api.env`, `/etc/wcapi-sync.env`, or tells the reader to use `sudo` for a job in the spec's scope table, except under "Without the tool", "First deploy" and "Migrating from the ESI prototype": `grep -n "etc/esi-api.env\|etc/wcapi-sync.env" README.md deploy/README.md`.
- [ ] **Step 4: Run the full check suite** (Global Constraints).
- [ ] **Step 5: Commit** — `docs: manage the server with wcapi-admin`

### Task 17: Rehearsal on a disposable machine

**Files:**
- Create: `deploy/rehearsal/Containerfile`, `deploy/rehearsal/prepare.sh`, `deploy/rehearsal/README.md`

This task touches only a local container. It never connects to the production server.

**Interfaces:**
- Consumes: everything above.
- Produces a container that looks like the production server before setup:
  - `Containerfile`: `FROM docker.io/library/ubuntu:26.04`; install `systemd systemd-sysv dbus polkitd git sudo curl ca-certificates openssh-client`; install `uv` to `/usr/local/bin` as in `deploy/README.md` step 2; `CMD ["/sbin/init"]`.
  - Run with `podman run -d --name wcapi-rehearsal --systemd=always -v "$PWD":/src:ro <image>`.
  - `prepare.sh` (run inside as root) reproduces "First deploy" steps 1, 4, 5 and 6 **as they are on `main` before this branch**, with these substitutions: the git remote is a bare repository `/srv/wcapi.git` created from `/src` (so "GitHub" is local and the rehearsal can push commits to it); the checkout starts at the commit before this branch's first commit; `/etc/esi-api.env` and `/etc/wcapi-sync.env` are created `root:root` 600 with `WCAPI_TURSO_URL=libsql://rehearsal.invalid` and a dummy credential; the replica file is built with `tests/conftest.py`'s `build_replica` into `/opt/esi-api/data/wcmktnewkeep.db`; user `orthel` exists with a password and no passwordless `sudo`, in groups `api`, `systemd-journal`, `sudo`. The data sync cannot reach Turso there, so "the data sync pulled successfully" is expected to fail in the rehearsal; every other check must pass.
  - `README.md`: the commands above and the checklist below, with a line to record the result of each.

- [ ] **Step 1: Build and prepare.** `podman build -t wcapi-rehearsal deploy/rehearsal`, run it, `podman exec wcapi-rehearsal /src/deploy/rehearsal/prepare.sh`. Expect `systemctl is-active esi-api` → `active` and `curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/api/freshness` → `401` inside the container.
- [ ] **Step 2: Setup.** Push this branch to `/srv/wcapi.git` `main`; run `git -C /opt/esi-api/app pull` as `api`, then `/opt/esi-api/app/deploy/wcapi-setup.sh --user orthel` as root. Expect the final line `Setup is complete. …`, both services `active`, `/etc/wcapi` mode `2770 root:wcapi-admin`, `/etc/esi-api.env` gone.
- [ ] **Step 3: Permissions, as `orthel` in a new login session** (`podman exec -it --user orthel wcapi-rehearsal bash -l` is not a login session with the new group; use `su - orthel` from a root shell):
  - `systemctl --no-ask-password restart esi-api.service` → exit 0.
  - `systemctl --no-ask-password stop esi-api.service` → refused (`Interactive authentication required`).
  - `systemctl --no-ask-password start wcapi-apply.service` → refused.
  - `systemctl --no-ask-password restart ssh.service` (or any other unit) → refused.
  - `git -C /opt/esi-api/app rev-parse HEAD` → prints a commit.
  - `wcapi-token list` → prints, with no `sudo`.
  - Record each result. These three facts were unverified in the handoff; if any fails, fix the rule or the setup script and add a test to `tests/test_deploy.py` for the cause.
- [ ] **Step 4: The tool, as `orthel`.** Run `wcapi-admin` in the container through `podman exec -it`. Walk: Home shows both services and the version; Restart → API; API tokens → New, Change access, Replace, Revoke; Logs → each source; Settings → change the interval and save (the data-sync health check fails as noted; use Put back previous settings and confirm the file is restored).
- [ ] **Step 5: Update.** Push a commit to `/srv/wcapi.git` that changes only a comment in `deploy/esi-api.service` and one in `src/wcapi/api/main.py`. In the tool: Home shows `1 change is ready to install`; Update lists it and the service file; Update now completes steps 1–4, and `/etc/systemd/system/esi-api.service` contains the new comment.
- [ ] **Step 6: Dropped connection.** Push another commit; press Update now and kill the `podman exec` session during "Install packages". Wait 60 s, reopen the tool: the new version is deployed and both services are running.
- [ ] **Step 7: Broken update and put-back.** Push a commit that makes `wcapi.api.main` raise at import. Update → step 5 fails → Put back previous version → the API answers 401 again and Home shows `1 change is ready to install`.
- [ ] **Step 8: Rescue.** Push a commit that makes `wcapi.admin.app` raise at import; update (the tool then cannot start). From the host, run the launcher's `--rescue` path against the container by setting `WCAPI_ADMIN_HOST` to a host alias whose `ssh` config uses `ProxyCommand`/`podman exec`, or run the same fixed command the launcher sends inside the container as `orthel`. Expect both services `active` and the tool starting again.
- [ ] **Step 9: Undo.** `wcapi-setup.sh --undo` as root. Expect `/etc/esi-api.env` and `/etc/wcapi-sync.env` back as `root:root` 600, the old service files installed, both services `active`, and `systemctl --no-ask-password restart esi-api.service` as `orthel` refused again. Run setup once more to confirm it still works after an undo.
- [ ] **Step 10: Record** every result in `deploy/rehearsal/README.md`, remove the container (`podman rm -f wcapi-rehearsal`), run the full check suite, and commit — `test: rehearsal recipe and results for wcapi-admin setup`.
