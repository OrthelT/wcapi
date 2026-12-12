"""The "Setup incomplete" screen: one sentence naming what is missing, and a way out."""

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import Screen
from textual.widgets import Footer, Static

from wcapi.admin.screens import admin_app

# What every screen passes to `AdminApp.setup_incomplete` when polkit refuses an action.
NOT_PERMITTED = "Setup incomplete: this account may not manage the services."
HELP = "Ask for help with this message, or run the setup script again."


class SetupScreen(Screen[None]):
    BINDINGS = [Binding("q", "app.quit", "quit")]

    def __init__(self, message: str):
        super().__init__()
        self.message = message

    def compose(self) -> ComposeResult:
        with Vertical(classes="frame") as frame:
            frame.border_title = self.app.title
            frame.border_subtitle = admin_app(self).server.host
            yield Static(self.message, id="setup-message", classes="error-line", markup=False)
            yield Static(HELP, classes="muted")
        yield Footer()
