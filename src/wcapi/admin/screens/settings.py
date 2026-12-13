"""Settings: minutes between data pulls, the Turso credential, and which websites may call the API.

The credential is a secret. It lives only in the `#credential` input while the owner types and
in the `Edit` handed to `settings.write`: never in another widget, a notification, a
`HealthResult`, an exception message or a log. `#credential` is emptied after every save attempt.
"""

from collections.abc import Sequence

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Button, Footer, Input, RadioButton, RadioSet, Static

from wcapi.admin import settings
from wcapi.admin.backend import (
    API_UNIT,
    PLAIN_NAMES,
    SYNC_UNIT,
    NotPermitted,
    Server,
    ServerError,
)
from wcapi.admin.health import HealthResult, apply_and_check, put_back
from wcapi.admin.screens import admin_app
from wcapi.admin.screens.setup import NOT_PERMITTED
from wcapi.admin.widgets import API_PAUSE, SYNC_PAUSE, ConfirmDialog, ResultPanel, printable

PUT_BACK = ("put-back", "Put back previous settings")
UNREADABLE = "A setting could not be read. Check the values and press Save to repair it."
PAUSES = {SYNC_UNIT: SYNC_PAUSE, API_UNIT: API_PAUSE}


class SecretInput(Input):
    """A password field whose contents can never be copied out: the credential is not read back."""

    def action_copy(self) -> None:
        """Do nothing: copying would put the secret on the clipboard."""

    def action_cut(self) -> None:
        """Do nothing: cutting would put the secret on the clipboard."""


def _minutes(value: float) -> str:
    return str(int(value)) if value == int(value) else str(value)


class SettingsScreen(Screen[None]):
    BINDINGS = [Binding("escape", "back", "back")]

    def __init__(self) -> None:
        super().__init__()
        self._busy = False
        self._view: settings.SettingsView | None = None
        self._bad: tuple[str, ...] = ()
        self._files: list = []
        self._units: list[str] = []

    @property
    def server(self) -> Server:
        return admin_app(self).server

    def compose(self) -> ComposeResult:
        with Vertical(classes="frame") as frame:
            frame.border_title = "Settings"
            frame.border_subtitle = self.server.host
            with Horizontal(classes="row"):
                yield Static("Pull every", classes="label wide")
                yield Input(id="interval", type="integer", compact=True)
                yield Static("minutes", classes="unit")
            with Horizontal(classes="row"):
                yield Static("Turso database", classes="label wide")
                yield Static("", id="turso-url", markup=False)
            with Horizontal(classes="row"):
                yield Static("Turso credential", classes="label wide")
                yield Static("", id="credential-state", markup=False)
                yield Button("Replace", id="credential-replace", compact=True)
            with Horizontal(classes="row"):
                yield Static("", classes="label wide")
                yield SecretInput(
                    id="credential", password=True, compact=True, placeholder="New credential"
                )
            with Horizontal(classes="row"):
                yield Static("Websites", classes="label wide")
                with RadioSet(id="origins-mode", compact=True):
                    yield RadioButton("Any website", id="origins-any", value=True)
                    yield RadioButton("Only these:", id="origins-only")
            with Horizontal(classes="row"):
                yield Static("", classes="label wide")
                yield Input(id="origins", compact=True, placeholder="https://example.com, …")
            yield Static("", id="settings-error", classes="failed", markup=False)
            with Horizontal(id="settings-buttons"):
                yield Button("Save", id="settings-save", variant="primary", compact=True)
                yield Button("Back", id="settings-back", compact=True)
            yield ResultPanel()
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#credential").display = False
        self._reload()

    def _reload(self) -> None:
        """Show what the files say now. An unreadable value shows its default and a hint."""
        server = self.server
        try:
            view, bad = settings.load_forgiving(server.api_env, server.sync_env)
        except PermissionError:
            admin_app(self).setup_incomplete(NOT_PERMITTED)
            return
        self._view, self._bad = view, bad
        self.query_one("#interval", Input).value = _minutes(view.interval_minutes)
        url = Text(f"{printable(view.turso_url)}  (shown only)")
        self.query_one("#turso-url", Static).update(url)
        self.query_one("#credential-state", Static).update(
            "set" if view.credential_set else "not set"
        )
        self._clear_credential()
        self.query_one("#origins", Input).value = ", ".join(view.origins)
        mode = self.query_one("#origins-any" if view.any_origin else "#origins-only", RadioButton)
        mode.value = True
        self._sync_origins_field()
        self._show_error(UNREADABLE if bad else "")

    def _clear_credential(self) -> None:
        field = self.query_one("#credential", Input)
        field.value = ""
        field.display = False

    def _sync_origins_field(self) -> None:
        only = self.query_one("#origins-only", RadioButton).value
        self.query_one("#origins", Input).disabled = not only

    def _show_error(self, message: str) -> None:
        self.query_one("#settings-error", Static).update(Text(message))

    # Actions. Every one is a no-op while a change is in progress.

    def action_back(self) -> None:
        # Leaving would hide the result of a change that may have left a service stopped.
        if not self._busy:
            self.app.pop_screen()

    def on_radio_set_changed(self, event: RadioSet.Changed) -> None:
        event.stop()
        self._sync_origins_field()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if self._busy:
            return
        match event.button.id:
            case "settings-back":
                self.action_back()
            case "settings-save":
                self._save()
            case "credential-replace":
                field = self.query_one("#credential", Input)
                field.display = True
                field.focus()
            case "put-back":
                self._busy = True
                self._put_back()

    def _save(self) -> None:
        field = self.query_one("#credential", Input)
        typed = field.value if field.display else None
        self._clear_credential()  # whatever happens next, the secret is out of the widget
        view = self._view
        if view is None:
            return
        server = self.server
        try:
            interval = settings.parse_interval(self.query_one("#interval", Input).value)
            any_origin = self.query_one("#origins-any", RadioButton).value
            origins = (
                ()
                if any_origin
                else settings.parse_origins(self.query_one("#origins", Input).value)
            )
            # A revealed but empty field means the credential is not being changed.
            credential = settings.parse_credential(typed) if typed else None
        except settings.SettingsError as error:
            self._show_error(str(error))
            return
        edits = settings.edits(
            view,
            server.api_env,
            server.sync_env,
            interval=interval,
            any_origin=any_origin,
            origins=origins,
            credential=credential,
            force=self._bad,
        )
        if not edits:
            self._show_error("Nothing was changed.")
            return
        self._show_error("")
        units = [u for u in (SYNC_UNIT, API_UNIT) if any(e.unit == u for e in edits)]
        files = [next(e.path for e in edits if e.unit == u) for u in units]
        names = " and ".join(PLAIN_NAMES[u] for u in units)
        question = f"Save and restart {names}? " + " ".join(PAUSES[u] for u in units)

        def confirmed(yes: bool | None) -> None:
            if yes:
                self._busy = True
                self._files, self._units = files, units
                self._run(edits, files, units)

        self.app.push_screen(ConfirmDialog(question, yes="Save"), confirmed)

    # Workers.

    @work(group="settings", exclusive=True)
    async def _run(
        self, edits: Sequence[settings.Edit], files: Sequence, units: Sequence[str]
    ) -> None:
        panel = self.query_one(ResultPanel)
        panel.show_working("Saving the settings…")
        server = self.server
        actions: tuple[tuple[str, str], ...] = ()
        written = False

        def write() -> None:
            nonlocal written
            written = True
            settings.write(edits)

        try:
            _, result = await apply_and_check(server, files, units, write)
        except NotPermitted:
            self._busy = False
            admin_app(self).setup_incomplete(NOT_PERMITTED)
            return
        except ServerError as error:
            result = HealthResult(False, error.summary, tuple(error.details.splitlines()))
            # Put-back only makes sense once the files were touched.
            actions = (PUT_BACK,) if written else ()
        else:
            if not result.ok:
                actions = (PUT_BACK,)
        self._busy = False
        self._reload()
        panel.show(result, actions=actions)

    @work(group="settings", exclusive=True)
    async def _put_back(self) -> None:
        panel = self.query_one(ResultPanel)
        panel.show_working("Putting back the previous settings…")
        server = self.server
        try:
            result = await put_back(server, self._files, self._units)
        except NotPermitted:
            admin_app(self).setup_incomplete(NOT_PERMITTED)
            return
        except ServerError as error:
            result = HealthResult(False, error.summary, tuple(error.details.splitlines()))
        finally:
            self._busy = False
        self._reload()
        panel.show(result)
