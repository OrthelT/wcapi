"""Home: whether the services run, which version is installed, what needs attention, the menu."""

from datetime import datetime, timedelta

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Footer, OptionList, Static
from textual.widgets.option_list import Option

from wcapi import tokens
from wcapi.admin import settings
from wcapi.admin.backend import (
    API_UNIT,
    APPLY_UNIT,
    FETCH_UNIT,
    ROLLBACK_UNIT,
    SYNC_UNIT,
    UPDATE_UNIT,
    GitState,
    NotPermitted,
    Server,
    ServerError,
    UnitState,
)
from wcapi.admin.health import PULL_OK
from wcapi.admin.screens import admin_app
from wcapi.admin.screens.logs import LogsScreen
from wcapi.admin.screens.restart import RestartScreen
from wcapi.admin.screens.settings import SettingsScreen
from wcapi.admin.screens.setup import NOT_PERMITTED
from wcapi.admin.screens.tokens import TokensScreen
from wcapi.admin.screens.update import UpdateScreen
from wcapi.admin.updates import API_SILENT_REFRESHES, Notice, api_misses, home_notices
from wcapi.admin.widgets import printable

NO_ANSWER = "The server did not answer. Press r to try again."
CHECK_FAILED = "Setup incomplete: journalctl or git could not be run on this server."
SETTINGS_UNREADABLE = (
    "Setup incomplete: a settings file in /etc/wcapi is missing or cannot be read."
)
BAD_SETTING = "A setting could not be read. Open Settings to fix it."
REFRESH_SECONDS = 3.0

MENU = (
    ("update", "Update"),
    ("restart", "Restart"),
    ("tokens", "API tokens"),
    ("logs", "Logs"),
    ("settings", "Settings"),
)
# A notice's action adds one of these at the top of the menu while the notice lasts.
NOTICE_ENTRIES = {
    "rollback": ("notice-rollback", "Put back previous version"),
    "restart": ("notice-restart", "Restart the services"),
    "watch": ("notice-watch", "Watch the update"),
}

STATE_WORDS = {
    "active": ("running", "ok"),
    "activating": ("starting", "working"),
    "deactivating": ("stopping", "working"),
    "failed": ("failed", "failed"),
}
STATE_CLASSES = ("ok", "working", "failed", "stopped")


def ago(span: timedelta) -> str:
    """How long ago, in words: "just now", "2 min ago", "3 hours ago", "2 days ago"."""
    seconds = span.total_seconds()
    if seconds < 60:
        return "just now"
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes} min ago"
    hours = minutes // 60
    if hours < 48:
        return "1 hour ago" if hours == 1 else f"{hours} hours ago"
    return f"{hours // 24} days ago"


def duration(span: timedelta) -> str:
    """A running time: "45s", "12m", "3h 12m", "2d 4h"."""
    seconds = max(0, int(span.total_seconds()))
    minutes, hours, days = seconds // 60, seconds // 3600, seconds // 86400
    if days:
        return f"{days}d {hours % 24}h"
    if hours:
        return f"{hours}h {minutes % 60}m"
    if minutes:
        return f"{minutes}m"
    return f"{seconds}s"


class _SetupProblem(Exception):
    """Something setup should have provided is missing: the message for the Setup screen."""


class Menu(OptionList):
    """An `OptionList` whose keys are listed in the footer."""

    BINDINGS = [
        Binding("down", "cursor_down", "move", key_display="↑↓"),
        Binding("enter", "select", "select", key_display="Enter"),
    ]


class HomeScreen(Screen[None]):
    BINDINGS = [
        Binding("r", "refresh", "refresh"),
        Binding("q", "app.quit", "quit"),
    ]

    def __init__(self) -> None:
        super().__init__()
        self._opened = False  # preflight passed
        self._checking = False  # a GitHub check is running
        self._check_failed = False
        self._notice_entries: list[str] = []
        self._notices: list[Notice] = []  # from the last refresh that worked
        self._no_answer = False  # the last refresh failed with a ServerError
        self._refreshing = 0  # refreshes running now
        self._token_count: int | None = None  # from the last refresh that could read them
        self._api_misses = 0  # refreshes in a row in which the API did not answer

    @property
    def server(self) -> Server:
        return admin_app(self).server

    def compose(self) -> ComposeResult:
        with Vertical(classes="frame") as frame:
            frame.border_title = self.app.title
            frame.border_subtitle = self.server.host
            with Horizontal(classes="row"):
                yield Static("API", classes="label")
                yield Static("", id="api-status", classes="status")
                yield Static("esi-api", classes="tech")
            with Horizontal(classes="row"):
                yield Static("Data sync", classes="label")
                yield Static("", id="sync-status", classes="status")
                yield Static("wcapi-sync", classes="tech")
            with Horizontal(classes="row"):
                yield Static("Version", classes="label")
                yield Static("", id="version", markup=False)
            with Horizontal(classes="row"):
                yield Static("", classes="label")
                yield Static("", id="version-check")
            yield Static("", id="notices", markup=False)
            yield Menu(*(self._option(key, label) for key, label in MENU), id="menu")
        yield Footer()

    def on_mount(self) -> None:
        self._open()
        self.set_interval(REFRESH_SECONDS, self._tick)

    def on_screen_resume(self) -> None:
        if self._opened and not self._refreshing:
            self._refresh_soon()

    def _tick(self) -> None:
        # Skip rather than replace: on a slow server, replacing would mean no refresh ever ends.
        if self._opened and self.is_current and not self._refreshing:
            self._refresh_soon()

    # Workers.

    @work(group="check", exclusive=True)
    async def _open(self) -> None:
        try:
            problem = (await self.server.preflight()).problem
        except ServerError:
            problem = CHECK_FAILED
        if problem is not None:
            admin_app(self).setup_incomplete(problem)
            return
        self._opened = True
        if await self._refresh():
            await self._check_github()

    @work(group="check", exclusive=True)
    async def _recheck(self) -> None:
        if await self._refresh():
            await self._check_github()

    @work(group="refresh")
    async def _refresh_soon(self) -> None:
        await self._refresh()

    async def _check_github(self) -> None:
        server = self.server
        self._checking, self._check_failed = True, False
        self._show_check_line("Checking GitHub…", "working")
        try:
            self._check_failed = not await server.start_and_wait(FETCH_UNIT)
        except NotPermitted:
            admin_app(self).setup_incomplete(NOT_PERMITTED)
            return
        except ServerError:
            self._check_failed = True
        finally:
            self._checking = False
        await self._refresh()

    async def _refresh(self) -> bool:
        """Read and show the current state. A failed request keeps the last known state on
        screen with one sentence above the notices; anything unexpected still crashes.
        False when the Setup screen has replaced this one."""
        self._refreshing += 1
        try:
            await self._load()
        except ServerError:
            self._no_answer = True
        except _SetupProblem as problem:
            self._opened = False  # no more refreshes
            admin_app(self).setup_incomplete(str(problem))
            return False
        else:
            self._no_answer = False
        finally:
            self._refreshing -= 1
        self._show_notices(self._notices)
        return True

    async def _load(self) -> None:
        server = self.server
        api, sync = await server.unit(API_UNIT), await server.unit(SYNC_UNIT)
        update, rollback = await server.unit(UPDATE_UNIT), await server.unit(ROLLBACK_UNIT)
        apply, fetch = await server.unit(APPLY_UNIT), await server.unit(FETCH_UNIT)
        git = await server.git()
        pull = await server.last_line(SYNC_UNIT, PULL_OK)
        misses = api_misses(
            self._api_misses,
            status=await server.api_status(),
            update=update,
            rollback=rollback,
            apply=apply,
        )
        try:
            interval = settings.load(server.api_env, server.sync_env).interval_minutes
            bad_setting = False
        except settings.SettingsError:
            interval, bad_setting = settings.DEFAULT_INTERVAL_MINUTES, True
        except OSError:
            raise _SetupProblem(SETTINGS_UNREADABLE) from None
        try:
            self._token_count = len(tokens.users(server.api_env))
        except (tokens.TokenError, OSError):
            self._token_count = None
        now = server.now()
        last_pull = pull.at if pull is not None else None

        since = api.active_since
        if misses >= API_SILENT_REFRESHES:
            self._show_line("#api-status", "● not answering", "failed")
        else:
            self._show_unit("#api-status", api, f"up {duration(now - since)}" if since else "")
        pulled = f"last pull {ago(now - last_pull)}" if last_pull else "no pull yet"
        self._show_unit("#sync-status", sync, pulled)
        self.query_one("#version", Static).update(
            Text(f"{git.head.short}  {printable(git.head.subject)}")
        )
        if not self._checking:
            self._show_check(git, fetch, now)
        notices = home_notices(
            now=now,
            update=update,
            rollback=rollback,
            apply=apply,
            api=api,
            sync=sync,
            git=git,
            last_pull=last_pull,
            interval_minutes=interval,
            api_misses=misses,
        )
        self._api_misses = misses
        self._notices = [Notice(BAD_SETTING, None), *notices] if bad_setting else notices

    # Showing what was read.

    def _show_unit(self, selector: str, state: UnitState, detail: str) -> None:
        word, kind = STATE_WORDS.get(state.active_state, ("stopped", "stopped"))
        line = f"● {word}"
        if state.active_state == "active" and detail:
            line += f"   {detail}"
        self._show_line(selector, line, kind)

    def _show_line(self, selector: str, line: str, kind: str) -> None:
        widget = self.query_one(selector, Static)
        widget.update(Text(line))
        widget.remove_class(*STATE_CLASSES).add_class(kind)

    def _show_check(self, git: GitState, fetch: UnitState, now: datetime) -> None:
        checked = f" · checked {ago(now - git.fetched_at)}" if git.fetched_at else ""
        if self._check_failed or fetch.active_state == "failed":
            self._show_check_line(f"✗ could not check GitHub{checked}", "failed")
        elif git.fetched_at is None:
            self._show_check_line("not checked yet", "stopped")
        elif git.pending:
            n = len(git.pending)
            changes = "1 change" if n == 1 else f"{n} changes"
            self._show_check_line(f"{changes} on GitHub{checked}", "working")
        else:
            self._show_check_line(f"✓ up to date{checked}", "ok")

    def _show_check_line(self, text: str, kind: str) -> None:
        widget = self.query_one("#version-check", Static)
        widget.update(Text(text))
        widget.remove_class(*STATE_CLASSES).add_class(kind)

    def _show_notices(self, notices: list[Notice]) -> None:
        lines = [NO_ANSWER] if self._no_answer else []
        lines += [notice.text for notice in notices]
        widget = self.query_one("#notices", Static)
        widget.update(Text("\n".join(lines)))
        widget.display = bool(lines)

        menu = self.query_one("#menu", Menu)
        menu.replace_option_prompt("tokens", self._prompt("tokens", "API tokens"))

        entries: list[str] = []
        for notice in notices:
            entry = NOTICE_ENTRIES.get(notice.action or "")
            if entry is not None and entry[0] not in entries:
                entries.append(entry[0])
        if entries == self._notice_entries:
            return
        self._notice_entries = entries
        labels = dict(NOTICE_ENTRIES.values())
        current = menu.highlighted_option
        menu.set_options(
            [Option(labels[entry], id=entry) for entry in entries]
            + [self._option(key, label) for key, label in MENU]
        )
        menu.highlighted = 0
        if current is not None and current.id is not None and current.id not in labels:
            menu.highlighted = menu.get_option_index(current.id)

    # The menu.

    def _prompt(self, key: str, label: str) -> Text:
        text = Text(label)
        if key == "tokens" and self._token_count is not None:
            text.append(f"   {self._token_count} issued", style="dim")
        return text

    def _option(self, key: str, label: str) -> Option:
        return Option(self._prompt(key, label), id=key)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option.id is not None:
            self.open_entry(event.option.id)

    def open_entry(self, entry: str) -> None:
        """Open what a menu entry names. Each screen's task adds its entry here."""
        match entry:
            case "restart" | "notice-restart":
                self.app.push_screen(RestartScreen())
            case "tokens":
                self.app.push_screen(TokensScreen())
            case "logs":
                self.app.push_screen(LogsScreen())
            case "update":
                self.app.push_screen(UpdateScreen("offer"))
            case "notice-watch":
                self.app.push_screen(UpdateScreen("watch"))
            case "notice-rollback":
                self.app.push_screen(UpdateScreen("rollback"))
            case "settings":
                self.app.push_screen(SettingsScreen())

    def action_refresh(self) -> None:
        if self._opened:
            self._recheck()
