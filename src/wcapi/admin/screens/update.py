"""Update: what is waiting on GitHub, installing it, and putting back the previous version.

The server does the work: the screen starts `wcapi-update` or `wcapi-rollback` (systemd then
starts `wcapi-apply` on its own) and only watches the units, so a dropped connection cannot
leave an update half done.
"""

from datetime import datetime, timedelta
from typing import Literal

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Button, Footer, Static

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
)
from wcapi.admin.health import DETAIL_LINES, HealthResult, check_units
from wcapi.admin.screens import admin_app
from wcapi.admin.screens.setup import NOT_PERMITTED
from wcapi.admin.updates import (
    STEPS,
    UpdateSnapshot,
    manual_steps,
    progress,
    service_file_changes,
    tool_changed,
    units_failed,
    units_finished,
)
from wcapi.admin.widgets import (
    API_PAUSE,
    SYNC_PAUSE,
    ConfirmDialog,
    ResultPanel,
    StepList,
    printable,
)

Mode = Literal["offer", "watch", "rollback"]

POLL_SECONDS = 1.0
FETCH_POLL_SECONDS = 0.5
WATCH_LOOKBACK = timedelta(hours=1)
LOG_UNITS = (UPDATE_UNIT, ROLLBACK_UNIT, APPLY_UNIT)
HEALTH_UNITS = (SYNC_UNIT, API_UNIT)

DIRTY = (
    "The server's copy has local changes, so it can't be updated from here. Nothing was changed."
)
LOST = (
    "Lost track of the update. It keeps running on the server. Go back and choose Watch the update."
)
SLOW = (
    "This is taking longer than expected. It keeps running on the server. "
    "Go back and choose Watch the update."
)
FETCH_FAILED = "Could not reach GitHub. Try again in a moment."
NOTHING_CHANGED = "Nothing was changed."
PUT_BACK = ("put-back", "Put back previous version")
PUT_BACK_QUESTION = "Put back the previous version? " + API_PAUSE + " " + SYNC_PAUSE
DID_NOT_FINISH = "The last update did not finish."
WATCH_DEADLINE = timedelta(minutes=20)  # the units' own start timeouts are 600 s and 120 s
MAX_MISSES = 5  # status reads in a row that may fail before the screen stops watching
LOG_LIMIT = 200


class UpdateScreen(Screen[None]):
    BINDINGS = [Binding("escape", "back", "back")]

    def __init__(self, mode: Mode = "offer") -> None:
        super().__init__()
        self.mode: Mode = mode
        self._busy = False  # an update or put-back is running
        self._checking = False  # "Check for a new version" is running
        self._git: GitState | None = None

    @property
    def server(self) -> Server:
        return admin_app(self).server

    def compose(self) -> ComposeResult:
        with Vertical(classes="frame") as frame:
            frame.border_title = "Update"
            frame.border_subtitle = self.server.host
            yield Static("", id="update-range", markup=False)
            yield Static("", id="update-changes", markup=False)
            yield Static("", id="update-service-files", markup=False)
            yield Static("", id="update-manual", classes="working", markup=False)
            yield Static(DIRTY, id="update-dirty", classes="failed", markup=False)
            with Horizontal(id="update-buttons"):
                yield Button("Update now", id="update-now", variant="primary", disabled=True)
                yield Button("Check for a new version", id="update-check")
                yield Button("Back", id="update-back")
            with Horizontal(id="steps-row"):
                yield StepList(STEPS, id="steps")
                # Beside the steps, not in the result panel: a check or a new result never
                # takes it away. (The button row above has no room for it at 80 columns.)
                with Vertical(id="steps-side"):
                    yield Button(PUT_BACK[1], id="update-put-back")
                    yield Button("Show details", id="show-details")
            yield Static("", id="update-log", markup=False)
            yield ResultPanel()
            yield Button("Reopen wcapi admin", id="reopen", variant="primary")
        yield Footer()

    def on_mount(self) -> None:
        hidden = ("#update-changes", "#update-service-files", "#update-manual", "#update-dirty")
        for selector in (*hidden, "#update-log", "#reopen"):
            self.query_one(selector).display = False
        self._open()

    # Showing the git state.

    def _show_git(self, git: GitState) -> None:
        self._git = git
        pending, remote = git.pending, git.remote
        if pending and remote is not None:
            span = f"{git.head.short} → {remote.short}"
        else:
            span = f"{git.head.short} · up to date"
        self.query_one("#update-range", Static).update(Text(span))

        changes = self.query_one("#update-changes", Static)
        if pending:
            noun = "1 change" if len(pending) == 1 else f"{len(pending)} changes"
            lines = [
                f"{noun} on GitHub",
                *(f"  • {printable(commit.subject)}" for commit in pending),
            ]
            changes.update(Text("\n".join(lines)))
        changes.display = bool(pending)

        services = service_file_changes(git.changed_paths)
        service_line = self.query_one("#update-service-files", Static)
        if services:
            noun = "a service file" if len(services) == 1 else "service files"
            service_line.update(
                Text(f"This update also changes {noun}: {printable(', '.join(services))}")
            )
        service_line.display = bool(services)

        manual = manual_steps(git.changed_paths)
        manual_lines = self.query_one("#update-manual", Static)
        if manual:
            lines = ["Needs a one-time manual step", *(f"  {printable(path)}" for path in manual)]
            manual_lines.update(Text("\n".join(lines)))
        manual_lines.display = bool(manual)

        self.query_one("#update-dirty").display = git.dirty
        self._enable_buttons()

    def _enable_buttons(self) -> None:
        locked = self._busy or self._checking
        git = self._git
        can_update = git is not None and bool(git.pending) and not git.dirty
        self.query_one("#update-now", Button).disabled = locked or not can_update
        self.query_one("#update-check", Button).disabled = locked
        self.query_one("#update-back", Button).disabled = self._busy
        # The owner, not the health check, judges whether a version is bad.
        put_back = self.query_one("#update-put-back", Button)
        put_back.display = git is not None and git.has_previous
        put_back.disabled = locked
        self.query_one("#steps-side").set_class(put_back.display, "-put-back")

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._enable_buttons()

    # Keys and buttons. While a job runs, only "Show details" does anything.

    def action_back(self) -> None:
        # Leaving would hide the result of an update that may have left a service stopped.
        if not self._busy:
            self.app.pop_screen()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button = event.button.id
        event.stop()
        if button == "show-details":
            log = self.query_one("#update-log")
            log.display = not log.display
            event.button.label = "Hide details" if log.display else "Show details"
            return
        # A check of GitHub does not change the server, so only Back is open during it.
        if self._busy or (self._checking and button != "update-back"):
            return
        match button:
            case "update-now":
                self._ask_update()
            case "update-check":
                self._checking = True
                self._enable_buttons()
                self._check()
            case "update-back":
                self.app.pop_screen()
            case "put-back" | "update-put-back":
                self._ask_put_back()
            case "reopen":
                self.app.exit("reopen")
            case _:
                pass

    def _ask_update(self) -> None:
        git = self._git
        if git is None or git.remote is None or not git.pending or git.dirty:
            return
        question = f"Update to {git.remote.short}? " + API_PAUSE + " " + SYNC_PAUSE

        def confirmed(yes: bool | None) -> None:
            if yes and not self._busy:
                self._set_busy(True)  # before the worker starts, so Esc is a no-op from now on
                self._run(UPDATE_UNIT, tool_changed(git.changed_paths))

        self.app.push_screen(ConfirmDialog(question, yes="Update now"), confirmed)

    def _ask_put_back(self) -> None:
        def confirmed(yes: bool | None) -> None:
            if yes and not self._busy:
                self._set_busy(True)
                # The running tool may differ from the files the put-back leaves on disk.
                self._run(ROLLBACK_UNIT, True)

        self.app.push_screen(ConfirmDialog(PUT_BACK_QUESTION, yes="Put back"), confirmed)

    # Workers.

    @work(group="update", exclusive=True)
    async def _open(self) -> None:
        server = self.server
        try:
            git = await server.git()
            self._show_git(git)
            if self.mode == "watch":
                found = await self._job_to_watch()
                if found is not None:
                    job, running = found
                    self._set_busy(True)
                    self.query_one(ResultPanel).show_working(self._working_text(job))
                    since = server.now() - WATCH_LOOKBACK
                    # start_head "" never matches HEAD, so the download shows as done. The
                    # installed range is unknown here, so Reopen is always offered.
                    await self._watch(job, since, "", reopen=True, watched=True, once=not running)
                    return
        except NotPermitted:
            self._busy = False
            admin_app(self).setup_incomplete(NOT_PERMITTED)
            return
        except ServerError as error:
            self._fail(error)
            return
        if self.mode == "rollback":
            if git.has_previous:
                self._ask_put_back()
            else:
                self.query_one(ResultPanel).show(
                    HealthResult(False, "There is no previous version to put back.")
                )

    async def _job_to_watch(self) -> tuple[str, bool] | None:
        """The job to attach to, and whether it still runs: the update or put-back running
        now, the latest one while wcapi-apply runs, or the latest one that finished within
        the last hour. None when there is nothing to watch."""
        server = self.server
        update, rollback = await server.unit(UPDATE_UNIT), await server.unit(ROLLBACK_UNIT)
        if update.active_state == "activating":
            return UPDATE_UNIT, True
        if rollback.active_state == "activating":
            return ROLLBACK_UNIT, True
        # One-shot units have no start time; finished_at is the only timestamp they set.
        if rollback.finished_at is not None and (
            update.finished_at is None or rollback.finished_at > update.finished_at
        ):
            latest, state = ROLLBACK_UNIT, rollback
        else:
            latest, state = UPDATE_UNIT, update
        if (await server.unit(APPLY_UNIT)).active_state == "activating":
            return latest, True
        if state.finished_at is not None and state.finished_at >= server.now() - WATCH_LOOKBACK:
            return latest, False
        return None

    @work(group="update", exclusive=True)
    async def _run(self, job: str, reopen: bool) -> None:
        # Imported here: the app module imports the Home screen, which imports this one.
        from wcapi.admin import app as app_module

        server = self.server
        self.query_one(ResultPanel).show_working(self._working_text(job))
        self.query_one("#reopen").display = False
        self.query_one(StepList).set_states(("waiting",) * len(STEPS))
        try:
            start_head = (await server.git()).head.sha
            # The update replaces the tool's own files on disk while it runs.
            app_module.preload()
            started_at = server.now()  # whole seconds: taken before the start, never after
            await server.start(job)
            await self._watch(job, started_at, start_head, reopen=reopen)
        except NotPermitted:
            self._busy = False
            admin_app(self).setup_incomplete(NOT_PERMITTED)
        except ServerError as error:
            self._fail(error)

    @work(group="check", exclusive=True)
    async def _check(self) -> None:
        server = self.server
        panel = self.query_one(ResultPanel)
        panel.show_working("Checking GitHub…")
        try:
            await server.start(FETCH_UNIT)
            while (fetch := await server.unit(FETCH_UNIT)).active_state == "activating":
                await server.sleep(FETCH_POLL_SECONDS)
            git = await server.git()
        except NotPermitted:
            self._checking = False
            admin_app(self).setup_incomplete(NOT_PERMITTED)
            return
        except ServerError as error:
            self._checking = False
            self._enable_buttons()
            panel.show(HealthResult(False, error.summary, tuple(error.details.splitlines())))
            return
        self._checking = False
        self._show_git(git)
        if fetch.result != "success":
            panel.show(HealthResult(False, FETCH_FAILED))
        else:
            panel.clear()

    # The watch loop.

    async def _watch(
        self,
        job: str,
        started_at: datetime,
        start_head: str,
        *,
        reopen: bool,
        watched: bool = False,
        once: bool = False,
    ) -> None:
        """Follow the job until it ends, then run the health check. With `once`, the job has
        already ended and is looked at once. A failed status read is retried; only the health
        check can raise ServerError."""
        server = self.server
        steps = self.query_one(StepList)
        # Measured from when watching begins: in watch mode `started_at` is an hour back.
        deadline = max(started_at, server.now()) + WATCH_DEADLINE
        misses = 0
        while True:
            try:
                snapshot = await self._snapshot(job, started_at, start_head)
                log = await self._show_log(started_at)
            except ServerError:
                misses += 1
                if misses >= MAX_MISSES:
                    self._stop_watching(LOST)
                    return
                await server.sleep(POLL_SECONDS)
                continue
            misses = 0
            states = progress(snapshot)
            steps.set_states((*states, "waiting"))
            if units_failed(snapshot):
                moved = await self._version_moved(job, start_head, snapshot.head)
                if moved is False:
                    # It stopped before the version changed: in the download step. (When
                    # watching, the starting version is unknown and progress cannot tell.)
                    steps.set_states(("failed",) + ("waiting",) * (len(STEPS) - 1))
                    text = f"{self._stopped_at(job, STEPS[0])} {NOTHING_CHANGED}"
                else:
                    text = self._stopped_at(job, STEPS[states.index("failed")])
                await self._finish(HealthResult(False, text, log), put_back=moved is not False)
                return
            if units_finished(snapshot):
                break
            if once:
                await self._finish(HealthResult(False, DID_NOT_FINISH, log))
                return
            if server.now() >= deadline:
                self._stop_watching(SLOW)
                return
            await server.sleep(POLL_SECONDS)

        steps.set_states((*states, "running"))
        # The job's end starts wcapi-apply, which restarts the services: journal lines from
        # before it belong to the old processes.
        since = snapshot.job.finished_at or started_at
        health = await check_units(server, HEALTH_UNITS, since=since)
        steps.set_states((*states, "done" if health.ok else "failed"))
        try:
            await self._show_log(started_at)
        except ServerError:
            pass  # the log view keeps its last lines
        if not health.ok:
            await self._finish(HealthResult(False, health.summary, health.details or log))
            return
        if watched:
            what = "The put-back" if job == ROLLBACK_UNIT else "The update"
            text = f"{what} has finished. {health.summary}"
        else:
            done = "Put back" if job == ROLLBACK_UNIT else "Updated to"
            text = f"{done} {snapshot.head[:7]}. {health.summary}"
        await self._finish(HealthResult(True, text), reopen=reopen)

    async def _snapshot(self, job: str, started_at: datetime, start_head: str) -> UpdateSnapshot:
        server = self.server
        return UpdateSnapshot(
            started_at=started_at,
            start_head=start_head,
            head=(await server.git()).head.sha,
            job=await server.unit(job),
            apply=await server.unit(APPLY_UNIT),
            api=await server.unit(API_UNIT),
            sync=await server.unit(SYNC_UNIT),
        )

    async def _version_moved(self, job: str, start_head: str, head: str) -> bool | None:
        """Whether the failed job changed the installed version, or None when that cannot be
        read. Only then is putting back the previous version the way back."""
        if start_head:
            return head != start_head
        # Watching a job this screen did not start: its starting version is unknown.
        try:
            git = await self.server.git()
        except ServerError:
            return None
        if job == ROLLBACK_UNIT:
            return not git.has_previous  # a put-back that moved HEAD leaves previous == HEAD
        return not git.pending  # an update that moved HEAD took it to origin/main

    async def _show_log(self, since: datetime) -> tuple[str, ...]:
        """Show the job's journal behind "Show details"; return its last lines."""
        lines = await self.server.journal(LOG_UNITS, since=since, limit=LOG_LIMIT)
        messages = tuple(printable(line.message) for line in lines)
        self.query_one("#update-log", Static).update(Text("\n".join(messages)))
        return messages[-DETAIL_LINES:]

    async def _finish(
        self, result: HealthResult, *, reopen: bool = False, put_back: bool = True
    ) -> None:
        try:
            git: GitState | None = await self.server.git()
        except ServerError:
            git = None  # the result still stands; Update now waits for the next git read
        self._busy = False
        if git is None:
            self._git = None
            self._enable_buttons()
        else:
            self._show_git(git)
        offer = put_back and not result.ok and git is not None and git.has_previous
        actions = (PUT_BACK,) if offer else ()
        panel = self.query_one(ResultPanel)
        panel.show(result, actions=actions)
        self.query_one("#reopen").display = result.ok and reopen
        panel.scroll_visible()

    def _stop_watching(self, text: str) -> None:
        """Stop following a job that may still run: unlock the screen, say so plainly, and
        keep Update now disabled until git has been read again."""
        self._busy = False
        self._git = None
        self._enable_buttons()
        self.query_one(ResultPanel).show_working(text)

    def _fail(self, error: ServerError) -> None:
        self._set_busy(False)
        result = HealthResult(False, error.summary, tuple(error.details.splitlines()))
        self.query_one(ResultPanel).show(result)

    @staticmethod
    def _working_text(job: str) -> str:
        return "Putting back the previous version…" if job == ROLLBACK_UNIT else "Updating…"

    @staticmethod
    def _stopped_at(job: str, step: str) -> str:
        if job == ROLLBACK_UNIT:
            return f"Putting back stopped at: {step}."
        return f"The update stopped at: {step}."
