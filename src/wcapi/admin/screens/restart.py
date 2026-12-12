"""Restart: the API, the data sync or both, then whether they came back."""

from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import Screen
from textual.widgets import Footer, OptionList, Static
from textual.widgets.option_list import Option

from wcapi.admin.backend import API_UNIT, SYNC_UNIT, NotPermitted, Server, ServerError
from wcapi.admin.health import HealthResult, restart_and_check
from wcapi.admin.screens import admin_app
from wcapi.admin.screens.setup import NOT_PERMITTED
from wcapi.admin.widgets import API_PAUSE, SYNC_PAUSE, ConfirmDialog, ResultPanel

# option id: (label, question, units). The API unit goes after the data sync.
CHOICES = {
    "api": ("API", "Restart the API? " + API_PAUSE, [API_UNIT]),
    "sync": ("Data sync", "Restart the data sync? " + SYNC_PAUSE, [SYNC_UNIT]),
    "both": (
        "Both",
        "Restart both? " + API_PAUSE + " " + SYNC_PAUSE,
        [SYNC_UNIT, API_UNIT],
    ),
}


class RestartScreen(Screen[None]):
    BINDINGS = [Binding("escape", "back", "back")]

    def __init__(self) -> None:
        super().__init__()
        self._busy = False

    def action_back(self) -> None:
        # Leaving would hide the result of a restart that may have left a service stopped.
        if not self._busy:
            self.app.pop_screen()

    @property
    def server(self) -> Server:
        return admin_app(self).server

    def compose(self) -> ComposeResult:
        with Vertical(classes="frame") as frame:
            frame.border_title = "Restart"
            frame.border_subtitle = self.server.host
            yield Static("What do you want to restart?", markup=False)
            yield OptionList(
                *(Option(label, id=key) for key, (label, _, _) in CHOICES.items()),
                id="restart-choice",
            )
            yield ResultPanel()
        yield Footer()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if self._busy or event.option.id is None:
            return
        _, question, units = CHOICES[event.option.id]

        def confirmed(yes: bool | None) -> None:
            if yes:
                self._busy = True  # before the worker starts, so Esc is a no-op from now on
                self._restart(units)

        self.app.push_screen(ConfirmDialog(question, yes="Restart"), confirmed)

    @work(group="restart", exclusive=True)
    async def _restart(self, units: list[str]) -> None:
        panel = self.query_one(ResultPanel)
        panel.show_working("Restarting…")
        try:
            result = await restart_and_check(self.server, units)
        except NotPermitted:
            admin_app(self).setup_incomplete(NOT_PERMITTED)
            return
        except ServerError as error:
            result = HealthResult(False, error.summary, tuple(error.details.splitlines()))
        finally:
            self._busy = False
        panel.show(result)
