"""wcapi-admin: the application shell, the command line, and what happens when it crashes."""

import argparse
import contextlib
import importlib
import io
import os
import pkgutil
import shutil
import sys
import tempfile
import traceback
import warnings
from pathlib import Path

from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.screen import Screen
from textual.widgets import Static

from wcapi.admin.backend import Server
from wcapi.admin.real import RealServer
from wcapi.admin.screens.home import HomeScreen
from wcapi.admin.screens.setup import SetupScreen
from wcapi.admin.sim import SCENARIOS, SimServer

MIN_WIDTH, MIN_HEIGHT = 60, 15
CRASHED = "wcapi admin hit a problem and closed. Details were saved to {path}."
CRASHED_UNSAVED = "wcapi admin hit a problem and closed. The details could not be saved."
# Modules that do work when imported: command-line entry points, and Textual's sleep benchmark.
PRELOAD_SKIP = ("__main__", "textual._sleep")


class TooSmallScreen(Screen[None]):
    """Covers every other screen while the terminal is below the minimum size."""

    BINDINGS = [Binding("q", "app.quit", "quit")]

    def compose(self) -> ComposeResult:
        yield Static("Make this window larger.", id="too-small")


class AdminApp(App[str]):
    CSS_PATH = "admin.tcss"
    TITLE = "wcapi admin"
    ENABLE_COMMAND_PALETTE = False  # no command entry anywhere
    # Short terminals get the class -short on every screen, which drops the blank lines.
    VERTICAL_BREAKPOINTS = [(0, "-short"), (22, "-tall")]

    def __init__(self, server: Server):
        super().__init__()
        self.server = server
        self.crashed = False
        self.crash_path: Path | None = None  # set when the crash details were saved

    def on_mount(self) -> None:
        self.theme = "ansi-dark"
        self.push_screen(HomeScreen())
        self._fit(self.size.width, self.size.height)

    def on_resize(self, event: events.Resize) -> None:
        self._fit(event.size.width, event.size.height)

    def _fit(self, width: int, height: int) -> None:
        """Keep exactly one `TooSmallScreen` on top while the terminal is too small, and none
        anywhere in the stack otherwise. A dialog can open above it while the window is small."""
        small = width < MIN_WIDTH or height < MIN_HEIGHT
        if small and isinstance(self.screen, TooSmallScreen):
            buried = self.screen_stack[:-1]
        else:
            buried = self.screen_stack
        for screen in buried:
            if isinstance(screen, TooSmallScreen):
                self._drop_buried(screen)
        if small and not isinstance(self.screen, TooSmallScreen):
            self.push_screen(TooSmallScreen())
        elif not small and isinstance(self.screen, TooSmallScreen):
            self.pop_screen()

    def _drop_buried(self, screen: Screen[None]) -> None:
        """Take a screen out from under the top one. Textual can only pop the top screen, so
        this edits the stack and then lets Textual suspend and remove it as `pop_screen` does."""
        self._screen_stack.remove(screen)
        self.call_later(self._replace_screen, screen)

    def setup_incomplete(self, message: str) -> None:
        """Replace every open screen with the "Setup incomplete" screen."""
        while len(self.screen_stack) > 1:
            self.pop_screen()
        self.push_screen(SetupScreen(message))
        self._fit(self.size.width, self.size.height)

    def _fatal_error(self) -> None:
        # Textual would print a traceback; the owner gets one sentence and a file instead.
        # This must never raise, or Textual's own traceback handling takes over.
        self.crashed = True
        try:
            self.crash_path = crash_report(traceback.format_exc())
        except Exception:
            self.crash_path = None
        finally:
            self._close_messages_no_wait()


def crash_report(text: str) -> Path:
    """Save the details to ~/.cache/wcapi-admin/last-error.txt, or to a new file in the
    temporary directory when the cache directory cannot be written."""
    path = Path.home() / ".cache" / "wcapi-admin" / "last-error.txt"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path
    except OSError:
        handle, name = tempfile.mkstemp(prefix="wcapi-admin-error-", suffix=".txt")
        with os.fdopen(handle, "w") as file:
            file.write(text)
        return Path(name)


def preload() -> None:
    """Import everything the tool could need, so an update replacing files on disk while the
    tool runs cannot break it."""
    quiet = io.StringIO()
    with (
        warnings.catch_warnings(),
        contextlib.redirect_stdout(quiet),
        contextlib.redirect_stderr(quiet),
    ):
        warnings.simplefilter("ignore")
        for package_name in ("wcapi.admin", "textual", "rich"):
            package = importlib.import_module(package_name)
            for module in pkgutil.walk_packages(
                package.__path__, f"{package_name}.", onerror=lambda _: None
            ):
                name = module.name
                if name in PRELOAD_SKIP or name.endswith(".__main__"):
                    continue
                try:
                    importlib.import_module(name)
                except Exception:  # optional parts: other platforms, extras not installed
                    pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="wcapi-admin", description="Manage the wcapi server with arrow keys and Enter."
    )
    parser.add_argument("--demo", action="store_true", help="use simulated data")
    parser.add_argument(
        "--scenario", choices=sorted(SCENARIOS), help="a simulated situation (implies --demo)"
    )
    args = parser.parse_args(argv)
    server: Server
    demo_root: Path | None = None
    if args.demo or args.scenario:
        demo_root = Path(tempfile.mkdtemp(prefix="wcapi-admin-demo-"))
        server = SimServer(demo_root, SCENARIOS[args.scenario or "ok"], realtime=True)
    else:
        server = RealServer()

    try:
        preload()
        app = AdminApp(server)
        result = app.run()
    finally:
        if demo_root is not None:  # the simulated settings files
            shutil.rmtree(demo_root, ignore_errors=True)
    if app.crashed:
        saved = app.crash_path
        print(CRASHED.format(path=saved) if saved else CRASHED_UNSAVED, file=sys.stderr)
        return 1
    if result == "reopen":
        os.execv(sys.argv[0], sys.argv)
    return app.return_code or 0


def run() -> None:
    sys.exit(main())
