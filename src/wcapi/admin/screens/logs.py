"""Logs: choose a source, a time range and "Errors only", and follow new lines."""

from datetime import datetime, timedelta

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Footer, Label, RadioButton, RadioSet, RichLog, Static, Switch

from wcapi.admin.backend import (
    API_UNIT,
    APPLY_UNIT,
    FETCH_UNIT,
    ROLLBACK_UNIT,
    SYNC_UNIT,
    UPDATE_UNIT,
    LogLine,
    Server,
    ServerError,
    is_error,
)
from wcapi.admin.screens import admin_app
from wcapi.admin.widgets import printable

FOLLOW_SECONDS = 2.0
LOG_LIMIT = 500
EMPTY_TEXT = "Nothing logged in this time range."
UNREADABLE_TEXT = "The logs could not be read. Try again in a moment."
LIMIT_TEXT = f"Showing the newest {LOG_LIMIT} lines."

# radio button id: the units it reads
SOURCES = {
    "source-api": [API_UNIT],
    "source-sync": [SYNC_UNIT],
    "source-updates": [FETCH_UNIT, UPDATE_UNIT, ROLLBACK_UNIT, APPLY_UNIT],
}
RANGES = ("range-15m", "range-1h", "range-today")


def format_line(line: LogLine) -> str:
    return f"{line.at.astimezone():%H:%M:%S}  {printable(line.message)}"


class LogsScreen(Screen[None]):
    BINDINGS = [
        Binding("escape", "back", "back"),
        Binding("tab", "app.focus_next", "next control"),
    ]

    def __init__(self) -> None:
        super().__init__()
        self._lines: list[str] = []
        self._cursor: str | None = None
        # Errors only: lines a reload showed that are newer than the cursor, so the first poll
        # after it does not show them twice.
        self._shown_ahead: set[str] = set()
        self._generation = 0  # bumped by every reload; a poll from an older view is dropped
        self._in_flight = 0  # loads and polls in flight

    @property
    def lines(self) -> list[str]:
        """The plain text of the lines shown."""
        return list(self._lines)

    @property
    def server(self) -> Server:
        return admin_app(self).server

    def action_back(self) -> None:
        # Reading changes nothing on the server, so leaving is always safe.
        self.app.pop_screen()

    def compose(self) -> ComposeResult:
        with Vertical(classes="frame", id="logs-frame") as frame:
            frame.border_title = "Logs"
            frame.border_subtitle = self.server.host
            with Horizontal(id="log-controls"):
                with Vertical(classes="log-choice"):
                    yield Label("Show", classes="label")
                    with RadioSet(id="log-source"):
                        yield RadioButton("API", id="source-api", value=True)
                        yield RadioButton("Data sync", id="source-sync")
                        yield RadioButton("Updates", id="source-updates")
                with Vertical(classes="log-choice"):
                    yield Label("From", classes="label")
                    with RadioSet(id="log-range"):
                        yield RadioButton("Last 15 minutes", id="range-15m", value=True)
                        yield RadioButton("Last hour", id="range-1h")
                        yield RadioButton("Today", id="range-today")
                with Vertical(classes="log-choice", id="log-errors-box"):
                    yield Label("Errors only", classes="label")
                    yield Switch(id="log-errors")
            yield Static(EMPTY_TEXT, id="log-empty", markup=False)
            yield Static(LIMIT_TEXT, id="log-limit", markup=False)
            yield Static("", id="log-notice", classes="failed", markup=False)
            yield RichLog(id="log-view", markup=False, highlight=False, wrap=True)
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#log-notice").display = False
        self.query_one("#log-limit").display = False
        self.set_interval(FOLLOW_SECONDS, self._tick)
        self._request_reload()

    # What the controls say.
    def _units(self) -> list[str]:
        pressed = self.query_one("#log-source", RadioSet).pressed_button
        return SOURCES[pressed.id if pressed and pressed.id else "source-api"]

    def _since(self) -> datetime:
        now = self.server.now()
        pressed = self.query_one("#log-range", RadioSet).pressed_button
        match pressed.id if pressed else None:
            case "range-1h":
                return now - timedelta(hours=1)
            case "range-today":
                return now.astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
            case _:
                return now - timedelta(minutes=15)

    def _errors_only(self) -> bool:
        return self.query_one("#log-errors", Switch).value

    # Loading and following.
    def _request_reload(self) -> None:
        self.run_worker(self.reload(), group="logs-reload", exclusive=True)

    def on_radio_set_changed(self, event: RadioSet.Changed) -> None:
        event.stop()
        self._request_reload()

    def on_switch_changed(self, event: Switch.Changed) -> None:
        event.stop()
        self._request_reload()

    def _tick(self) -> None:
        # Skip a tick while a load or poll is still running.
        if self._in_flight == 0:
            self.run_worker(self.poll(), group="logs-poll")

    def _show_empty(self, text: str | None) -> None:
        empty = self.query_one("#log-empty", Static)
        empty.display = text is not None
        if text is not None:
            empty.update(text)

    def _show_notice(self, text: str | None) -> None:
        notice = self.query_one("#log-notice", Static)
        notice.display = text is not None
        if text is not None:
            notice.update(text)

    def _append(self, lines: list[LogLine], *, follow: bool) -> None:
        view = self.query_one("#log-view", RichLog)
        errors_only = self._errors_only()
        error_color = self.app.get_css_variables()["error"]
        for line in lines:
            if errors_only and not is_error(line):
                continue
            text = format_line(line)
            self._lines.append(text)
            view.write(Text(text, style=error_color if is_error(line) else ""), scroll_end=follow)

    async def reload(self) -> None:
        """Read the lines of the chosen source and range again, from scratch."""
        self._generation += 1
        generation = self._generation
        self._in_flight += 1
        server, units, since = self.server, self._units(), self._since()
        errors_only = self._errors_only()
        try:
            if errors_only:
                # Filtered by the server, so an error older than the newest 500 lines still
                # shows. Following starts at the newest line of any kind, read first: a poll
                # then never searches back to the last error.
                newest = await server.journal(units, since=since, limit=1)
                lines = await server.journal(units, since=since, limit=LOG_LIMIT, errors_only=True)
                cursor = newest[-1].cursor if newest else None
            else:
                lines = await server.journal(units, since=since, limit=LOG_LIMIT)
                cursor = lines[-1].cursor if lines else None
        except ServerError:
            if generation == self._generation:
                self._reset()
                self._show_empty(UNREADABLE_TEXT)
            return
        finally:
            self._in_flight -= 1
        if generation != self._generation:
            return
        self._reset()
        self._append(lines, follow=True)
        self._cursor = cursor
        if errors_only:
            self._shown_ahead = {line.cursor for line in lines}
        self.query_one("#log-limit").display = len(lines) >= LOG_LIMIT
        self._show_empty(None if self._lines else EMPTY_TEXT)

    def _reset(self) -> None:
        self._lines = []
        self._cursor = None
        self._shown_ahead = set()
        self.query_one("#log-limit").display = False
        self._show_notice(None)
        self.query_one("#log-view", RichLog).clear()

    async def poll(self) -> None:
        """Add the lines logged since the last one shown."""
        if self._cursor is None:
            # Nothing loaded yet (or the range was empty): look again from the range's start.
            if self._in_flight == 0:
                await self.reload()
            return
        generation = self._generation
        self._in_flight += 1
        try:
            lines = await self.server.journal(self._units(), after=self._cursor)
        except ServerError:
            # The lines shown and the cursor stay, so the next tick tries again.
            if generation == self._generation:
                self._show_notice(UNREADABLE_TEXT)
            return
        finally:
            self._in_flight -= 1
        if generation != self._generation:
            return
        self._show_notice(None)
        if not lines:
            return
        self._cursor = lines[-1].cursor
        lines = [line for line in lines if line.cursor not in self._shown_ahead]
        self._shown_ahead = set()  # the cursor is past all of them now
        # Follow only a view that is at the bottom; one the owner scrolled up stays put.
        self._append(lines, follow=self.query_one("#log-view", RichLog).is_vertical_scroll_end)
        if self._lines:
            self._show_empty(None)
