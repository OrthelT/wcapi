"""API tokens: who has one, what it reaches, and issuing, changing, replacing and revoking.

A token is a secret shown exactly once. It lives only in the return value of `tokens.add` /
`tokens.replace`, in `TokenReveal` and in its `#token-value` widget: never in a log, a
notification, an exception, a `HealthResult`, or on `TokensScreen` or the app.
"""

from collections.abc import Callable

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen, Screen
from textual.widgets import Button, Checkbox, DataTable, Footer, Input, Static

from wcapi import tokens
from wcapi.admin.backend import API_UNIT, NotPermitted, Server, ServerError
from wcapi.admin.health import HealthResult, apply_and_check, put_back
from wcapi.admin.screens import admin_app
from wcapi.admin.screens.setup import NOT_PERMITTED
from wcapi.admin.widgets import API_PAUSE, ConfirmDialog, ResultPanel, printable

PUT_BACK = ("put-back", "Put back previous settings")
FRESHNESS_ONLY = "freshness only"


class TokenForm(ModalScreen[tuple[str, list[str]] | None]):
    """A name and the features a token may reach. Dismisses with (name, features) or None."""

    BINDINGS = [Binding("escape", "cancel", "cancel")]

    def __init__(self, *, username: str | None = None, features: frozenset[str] = frozenset()):
        super().__init__()
        self.username, self.features = username, features

    def compose(self) -> ComposeResult:
        editing = self.username is not None
        with Vertical(id="token-form") as box:
            box.border_title = "Change access" if editing else "New token"
            yield Static("Name", classes="muted")
            yield Input(self.username or "", id="token-name", disabled=editing)
            for feature in tokens.FEATURES:
                yield Checkbox(feature.title(), feature in self.features, id=f"feature-{feature}")
                if help_text := tokens.FEATURE_HELP.get(feature, ""):
                    yield Static(help_text, id=f"help-{feature}", classes="help", markup=False)
            yield Static("Neither box: /api/freshness only", classes="muted", markup=False)
            yield Static(
                "Saving restarts the API (about 2 seconds)."
                if editing
                else "Creating a token restarts the API (about 2 seconds).",
                id="token-restart-note",
                classes="muted",
                markup=False,
            )
            yield Static("", id="token-error", classes="failed", markup=False)
            with Horizontal(id="token-buttons"):
                yield Button("Cancel", id="token-cancel")
                yield Button("Save" if editing else "Create", id="token-save", variant="primary")

    def on_mount(self) -> None:
        if self.username is None:
            self.query_one("#token-name", Input).focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self._save()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "token-save":
            self._save()
        else:
            self.dismiss(None)

    def _save(self) -> None:
        name = self.username
        if name is None:
            name = self.query_one("#token-name", Input).value
            try:
                tokens.validate_username(name)
                taken = {user.username for user in tokens.users(admin_app(self).server.api_env)}
            except tokens.TokenError as error:
                self._show_error(str(error))
                return
            if name in taken:
                self._show_error(f"{name} already has a token. Replace it from the list instead.")
                return
        chosen = [f for f in tokens.FEATURES if self.query_one(f"#feature-{f}", Checkbox).value]
        self.dismiss((name, chosen))

    def _show_error(self, message: str) -> None:
        self.query_one("#token-error", Static).update(Text(message))


class TokenReveal(ModalScreen[None]):
    """The one place a token is shown. Esc does not close it; only the button does."""

    def __init__(self, username: str, token: str):
        super().__init__()
        self.username = username
        self._token = token

    def compose(self) -> ComposeResult:
        with Vertical(id="token-reveal") as box:
            box.border_title = "New token"
            yield Static(Text(f"Token for {printable(self.username)}"), classes="muted")
            yield Static(Text(self._token), id="token-value", markup=False)
            yield Static("This is shown once.", markup=False)
            yield Static(
                "To select it by hand, hold Shift (Option on a Mac) and drag across it.",
                classes="muted",
                markup=False,
            )
            yield Static("", id="token-copied", classes="ok", markup=False)
            with Horizontal(id="token-buttons"):
                yield Button("Copy", id="token-copy")
                yield Button("I have the token", id="token-done", variant="primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "token-copy":
            self.app.copy_to_clipboard(self._token)
            self.query_one("#token-copied", Static).update("Copied, if your terminal allows it.")
        elif event.button.id == "token-done":
            if self.app.clipboard == self._token:
                # Textual 8.2.8 has no public way to clear it, and Input paste reads it.
                self.app._clipboard = ""
            self._token = ""
            self.dismiss(None)


class TokensScreen(Screen[None]):
    BINDINGS = [
        Binding("n", "new", "new"),
        Binding("enter", "change", "change access"),
        Binding("p", "replace", "replace"),
        Binding("x", "revoke", "revoke"),
        Binding("escape", "back", "back"),
    ]

    def __init__(self) -> None:
        super().__init__()
        self._busy = False
        self._put_back_text = ""

    @property
    def server(self) -> Server:
        return admin_app(self).server

    def compose(self) -> ComposeResult:
        with Vertical(classes="frame") as frame:
            frame.border_title = "API tokens"
            frame.border_subtitle = self.server.host
            yield Static("", id="token-count", markup=False)
            yield DataTable(id="tokens", cursor_type="row")
            yield ResultPanel()
        yield Footer()

    def on_mount(self) -> None:
        self._reload()

    def _reload(self) -> None:
        table = self.query_one("#tokens", DataTable)
        table.clear(columns=True)
        table.add_column("Name")
        for feature in tokens.FEATURES:
            table.add_column(feature.title())
        table.add_column("")
        try:
            users = tokens.users(self.server.api_env)
        except tokens.TokenError as error:
            self.query_one(ResultPanel).show(HealthResult(False, str(error)))
            return
        except PermissionError:
            admin_app(self).setup_incomplete(NOT_PERMITTED)
            return
        for user in users:
            marks = ["✓" if feature in user.features else "" for feature in tokens.FEATURES]
            note = "" if user.features else FRESHNESS_ONLY
            table.add_row(Text(printable(user.username)), *marks, note, key=user.username)
        self.query_one("#token-count", Static).update(f"{len(users)} issued")

    def _selected(self) -> str | None:
        table = self.query_one("#tokens", DataTable)
        if table.row_count == 0:
            return None
        return table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value

    def _features_of(self, username: str) -> frozenset[str]:
        for user in tokens.users(self.server.api_env):
            if user.username == username:
                return user.features
        return frozenset()

    # Actions. Every one is a no-op while a change is in progress.

    def action_back(self) -> None:
        # Leaving would hide the result of a change that may have left the API stopped.
        if not self._busy:
            self.app.pop_screen()

    def action_new(self) -> None:
        if self._busy:
            return

        def made(answer: tuple[str, list[str]] | None) -> None:
            if answer is not None:
                name, features = answer
                self._apply(
                    lambda: tokens.add(self.server.api_env, name, features),
                    name,
                    issues_token=True,
                )

        self.app.push_screen(TokenForm(), made)

    def action_change(self) -> None:
        name = self._selected()
        if self._busy or name is None:
            return
        try:
            current = self._features_of(name)
        except tokens.TokenError as error:
            self.query_one(ResultPanel).show(HealthResult(False, str(error)))
            return

        def changed(answer: tuple[str, list[str]] | None) -> None:
            if answer is not None and frozenset(answer[1]) != current:
                self._apply(
                    lambda: tokens.set_features(self.server.api_env, name, answer[1]),
                    name,
                    issues_token=False,
                )

        self.app.push_screen(TokenForm(username=name, features=current), changed)

    def action_replace(self) -> None:
        name = self._selected()
        if self._busy or name is None:
            return

        def confirmed(yes: bool | None) -> None:
            if yes:
                self._apply(
                    lambda: tokens.replace(self.server.api_env, name), name, issues_token=True
                )

        question = (
            f"Replace the token for {printable(name)}? The old token stops working. " + API_PAUSE
        )
        self.app.push_screen(ConfirmDialog(question, yes="Replace"), confirmed)

    def action_revoke(self) -> None:
        name = self._selected()
        if self._busy or name is None:
            return

        def confirmed(yes: bool | None) -> None:
            if yes:
                self._apply(
                    lambda: tokens.revoke(self.server.api_env, name), name, issues_token=False
                )

        question = f"Revoke the token for {printable(name)}? " + API_PAUSE
        self.app.push_screen(ConfirmDialog(question, yes="Revoke"), confirmed)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        event.stop()
        self.action_change()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id != PUT_BACK[0] or self._busy:
            return
        event.stop()
        if not self._put_back_text:
            self._busy = True
            self._put_back()  # nothing is lost by putting back a revoke or an access change
            return

        def confirmed(yes: bool | None) -> None:
            if yes:
                self._busy = True
                self._put_back()

        self.app.push_screen(ConfirmDialog(self._put_back_text, yes="Put back"), confirmed)

    # Workers.

    def _apply(self, write: Callable[[], str | None], name: str, *, issues_token: bool) -> None:
        self._busy = True  # before the worker starts, so Esc and the keys are no-ops from now on
        self._put_back_text = (
            "Put back previous settings? The token you just created will stop working. " + API_PAUSE
            if issues_token
            else ""
        )
        self._run(write, name)

    @work(group="tokens", exclusive=True)
    async def _run(self, write: Callable[[], str | None], name: str) -> None:
        panel = self.query_one(ResultPanel)
        panel.show_working("Changing the tokens…")
        server = self.server
        actions: tuple[tuple[str, str], ...] = ()
        issued: list[str] = []  # the write's return value, kept even if the restart fails
        written = False

        def capture() -> str | None:
            nonlocal written
            written = True
            value = write()
            if value is not None:
                issued.append(value)
            return value

        token: str | None = None
        try:
            token, result = await apply_and_check(server, [server.api_env], [API_UNIT], capture)
        except tokens.TokenError as error:
            result = HealthResult(False, str(error))
        except NotPermitted:
            self._busy = False
            admin_app(self).setup_incomplete(NOT_PERMITTED)
            return
        except ServerError as error:
            # A change that was written may have issued a token; it is valid, so show it.
            token = issued[0] if issued else None
            result = HealthResult(False, error.summary, tuple(error.details.splitlines()))
            # Put-back only makes sense once the file was touched.
            actions = (PUT_BACK,) if written else ()
        else:
            if not result.ok:
                actions = (PUT_BACK,)

        def show_result(_: None = None) -> None:
            self._busy = False
            self._reload()
            panel.show(result, actions=actions)

        if token is None:
            show_result()
        else:
            # The token exists and is valid even if the check failed: show it first. The
            # screen is pushed, not awaited, so this worker ends and the token is not kept.
            self.app.push_screen(TokenReveal(name, token), show_result)

    @work(group="tokens", exclusive=True)
    async def _put_back(self) -> None:
        panel = self.query_one(ResultPanel)
        panel.show_working("Putting back the previous settings…")
        server = self.server
        try:
            result = await put_back(server, [server.api_env], [API_UNIT])
        except NotPermitted:
            admin_app(self).setup_incomplete(NOT_PERMITTED)
            return
        except ServerError as error:
            result = HealthResult(False, error.summary, tuple(error.details.splitlines()))
        finally:
            self._busy = False
        self._reload()
        panel.show(result)
