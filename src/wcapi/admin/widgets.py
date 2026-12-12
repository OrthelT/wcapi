"""Widgets the screens share: a confirmation dialog, a step list and a result panel."""

import unicodedata
from collections.abc import Sequence

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Collapsible, Static

from wcapi.admin.health import HealthResult
from wcapi.admin.updates import StepState

API_PAUSE = "The API will be unavailable for about 2 seconds."
SYNC_PAUSE = "Data pulls pause for a few seconds."

_BIDI_OVERRIDES = frozenset(chr(c) for c in (*range(0x202A, 0x202F), *range(0x2066, 0x206A)))


def printable(text: str) -> str:
    """`text` that is safe to show: control characters (ESC, NUL, DEL, C1) and bidi overrides
    become "\ufffd", a tab becomes four spaces, a newline stays. Use it on every untrusted
    string before it reaches the screen; markup is a separate matter (`markup=False`)."""
    out = []
    for char in text:
        if char == "\n":
            out.append(char)
        elif char == "\t":
            out.append("    ")
        elif unicodedata.category(char) == "Cc" or char in _BIDI_OVERRIDES:
            out.append("\ufffd")
        else:
            out.append(char)
    return "".join(out)


STEP_SYMBOLS: dict[StepState, str] = {"waiting": "·", "running": "◐", "done": "✓", "failed": "✗"}


class ConfirmDialog(ModalScreen[bool]):
    """A question with two buttons. Dismisses with True for "yes". Cancel has the focus."""

    BINDINGS = [Binding("escape", "cancel", "cancel")]

    def __init__(self, text: str, *, yes: str, no: str = "Cancel"):
        super().__init__()
        self.text, self.yes, self.no = text, yes, no

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-box"):
            yield Static(self.text, id="confirm-text", markup=False)
            with Horizontal(id="confirm-buttons"):
                yield Button(self.no, id="confirm-no")
                yield Button(self.yes, id="confirm-yes", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#confirm-no", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(event.button.id == "confirm-yes")

    def action_cancel(self) -> None:
        self.dismiss(False)


class StepList(Static):
    """One line per step: `·` waiting, `◐` running, `✓` done, `✗` failed."""

    def __init__(self, labels: Sequence[str], **kw):
        super().__init__(markup=False, **kw)
        self.labels = tuple(labels)
        self.set_states(("waiting",) * len(self.labels))

    def set_states(self, states: Sequence[StepState]) -> None:
        lines = [
            f"{STEP_SYMBOLS[state]} {label}"
            for state, label in zip(states, self.labels, strict=True)
        ]
        self.update(Text("\n".join(lines)))


class ResultPanel(Vertical):
    """The outcome of a restart or check: one sentence, the details behind "Details", and
    optional action buttons whose widget id is the action id (pressing bubbles to the screen)."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.display = False
        self._buttons: dict[str, Button] = {}

    def compose(self) -> ComposeResult:
        yield Static("", id="result", markup=False)
        with Collapsible(title="Details", collapsed=True, id="details"):
            yield Static("", id="details-text", markup=False)
        yield Horizontal(id="result-actions")

    def show(self, result: HealthResult, *, actions: Sequence[tuple[str, str]] = ()) -> None:
        self._show_sentence(result.summary, "ok" if result.ok else "failed")
        details = self.query_one("#details", Collapsible)
        details.collapsed = True
        details.display = bool(result.details)
        self.query_one("#details-text", Static).update(Text(printable("\n".join(result.details))))
        self._show_actions(actions)

    def show_working(self, text: str) -> None:
        """A sentence while something runs: no details, no buttons."""
        self._show_sentence(text, "working")
        self.query_one("#details", Collapsible).display = False
        self._show_actions(())

    def clear(self) -> None:
        self.display = False

    def _show_sentence(self, text: str, kind: str) -> None:
        self.display = True
        result = self.query_one("#result", Static)
        result.update(Text(printable(text)))
        result.remove_class("ok", "working", "failed").add_class(kind)

    def _show_actions(self, actions: Sequence[tuple[str, str]]) -> None:
        # Buttons are kept and hidden, not removed: removal is asynchronous and the next
        # `show` may want the same id again.
        row = self.query_one("#result-actions", Horizontal)
        wanted = dict(actions)
        for action_id, label in wanted.items():
            button = self._buttons.get(action_id)
            if button is None:
                button = self._buttons[action_id] = Button(label, id=action_id)
                row.mount(button)
            button.label = label
        for action_id, button in self._buttons.items():
            button.display = action_id in wanted
        row.display = bool(wanted)
