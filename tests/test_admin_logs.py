import asyncio
from datetime import timedelta
from pathlib import Path

from textual.widgets import RadioSet, RichLog, Static, Switch

from admin_util import settle, text_of
from wcapi.admin.app import AdminApp
from wcapi.admin.backend import API_UNIT, SYNC_UNIT, UPDATE_UNIT, ServerError
from wcapi.admin.screens.home import HomeScreen
from wcapi.admin.screens.logs import LIMIT_TEXT, UNREADABLE_TEXT, LogsScreen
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


async def test_updates_source_reads_the_update_units(tmp_path: Path):
    sim = SimServer(tmp_path)
    sim.log(API_UNIT, "api line")
    sim.log(UPDATE_UNIT, "update line")
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        screen = await open_logs(pilot)
        await pilot.click("#source-updates")
        await settle(pilot)
        messages = [ln.split("  ", 1)[1] for ln in screen.lines]
        assert "update line" in messages and "api line" not in messages


async def test_ranges_use_local_time(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        screen = await open_logs(pilot)
        now = sim.now()
        local_midnight = now.astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
        sim.log(API_UNIT, "now")
        await pilot.click("#range-1h")
        await settle(pilot)
        assert screen.lines[-1].endswith("now")
        assert screen._since() == sim.now() - timedelta(hours=1)
        await pilot.click("#range-today")
        await settle(pilot)
        assert screen._since() == local_midnight
        assert screen.lines[-1].endswith("now")
        assert screen.lines[-1].split("  ", 1)[0] == sim.now().astimezone().strftime("%H:%M:%S")


async def test_a_poll_in_flight_during_a_reload_is_dropped(tmp_path: Path):
    sim = SimServer(tmp_path)
    sim.log(API_UNIT, "old view")
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        screen = await open_logs(pilot)
        release = asyncio.Event()
        real = sim.journal

        async def slow(units, **kwargs):
            lines = await real(units, **kwargs)
            if "after" in kwargs:
                await release.wait()
            return lines

        sim.journal = slow  # type: ignore[method-assign]
        sim.log(API_UNIT, "late line")
        poll = asyncio.create_task(screen.poll())
        await pilot.pause()
        await pilot.click("#source-sync")  # reload to a different source
        await settle(pilot)
        release.set()
        await poll
        assert not any("late line" in ln for ln in screen.lines)
        assert not any("old view" in ln for ln in screen.lines)


async def test_a_failed_read_shows_one_line_and_the_screen_keeps_working(tmp_path: Path):
    sim = SimServer(tmp_path)
    sim.log(API_UNIT, "fine")
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        screen = await open_logs(pilot)
        real = sim.journal
        failing = True

        async def journal(units, **kwargs):
            if failing:
                raise ServerError("journalctl failed", "boom")
            return await real(units, **kwargs)

        sim.journal = journal  # type: ignore[method-assign]
        await pilot.click("#log-errors")
        await settle(pilot)
        assert text_of(app, "#log-empty") == UNREADABLE_TEXT
        assert app.screen.query_one("#log-empty").display
        failing = False
        await pilot.click("#log-errors")
        await settle(pilot)
        assert any("fine" in ln for ln in screen.lines)
        empty = app.screen.query_one("#log-empty", Static)
        assert not empty.display or text_of(app, "#log-empty") != UNREADABLE_TEXT
        assert not empty.display


async def test_timer_ticks_poll_but_skip_while_busy(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        screen = await open_logs(pilot)
        calls = 0
        real = sim.journal

        async def journal(units, **kwargs):
            nonlocal calls
            calls += 1
            return await real(units, **kwargs)

        sim.journal = journal  # type: ignore[method-assign]
        sim.log(API_UNIT, "a")
        await pilot.pause(2.3)
        await settle(pilot)
        assert any(ln.endswith("a") for ln in screen.lines)
        screen._in_flight = 1  # a load is still running
        before = calls
        screen._tick()
        await settle(pilot)
        assert calls == before


async def test_esc_goes_back_and_tab_reaches_every_control(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        screen = await open_logs(pilot)
        seen = []
        for _ in range(5):
            await pilot.press("tab")
            focused = app.focused
            seen.append(focused.id if focused else None)
        assert {"log-source", "log-range", "log-errors", "log-view"} <= set(seen)
        # Arrows and Enter pick any of the three buttons in a set.
        source = screen.query_one("#log-source", RadioSet)
        source.focus()
        await pilot.press("down", "enter")
        await settle(pilot)
        assert source.pressed_index == 1
        keys = set(screen.active_bindings)
        assert {"escape", "tab"} <= keys
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, HomeScreen)


async def test_home_menu_opens_logs(tmp_path: Path):
    sim = SimServer(tmp_path)
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        await settle(pilot)
        assert isinstance(app.screen, HomeScreen)
        app.screen.open_entry("logs")
        await settle(pilot)
        assert isinstance(app.screen, LogsScreen)


async def test_layout_fits_80_by_24(tmp_path: Path):
    sim = SimServer(tmp_path)
    for i in range(60):
        sim.log(API_UNIT, f"line {i}")
    app = AdminApp(sim)
    async with app.run_test(size=(80, 24)) as pilot:
        await open_logs(pilot)
        for selector in ("#log-source", "#log-range", "#log-errors", "#log-view"):
            region = app.screen.query_one(selector).region
            assert region.width > 0 and region.height > 0, selector
            assert region.right <= 80 and region.bottom <= 24, selector
        assert app.screen.query_one("#log-view", RichLog).region.height >= 8
        assert app.screen.query_one("#log-errors", Switch).region.height > 0


async def test_control_characters_never_reach_the_view(tmp_path: Path):
    sim = SimServer(tmp_path)
    sim.log(API_UNIT, "a\x1b[31mb\x1b]0;x\x07")
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        screen = await open_logs(pilot)
        assert any(ln.endswith("b\ufffd]0;x\ufffd") or "b" in ln for ln in screen.lines)
        assert all("\x1b" not in ln and "\x07" not in ln for ln in screen.lines)
        view = screen.query_one("#log-view", RichLog)
        assert all("\x1b" not in strip.text for strip in view.lines)


async def test_scrolling_up_is_not_undone_by_a_poll(tmp_path: Path):
    sim = SimServer(tmp_path)
    for i in range(80):
        sim.log(API_UNIT, f"line {i}")
    app = AdminApp(sim)
    async with app.run_test(size=(100, 24)) as pilot:
        screen = await open_logs(pilot)
        view = screen.query_one("#log-view", RichLog)
        await pilot.pause()
        assert view.max_scroll_y > 0 and view.scroll_y == view.max_scroll_y  # followed to the end
        view.scroll_to(y=3, animate=False)
        await pilot.pause()
        sim.log(API_UNIT, "new line")
        await screen.poll()
        await pilot.pause()
        assert view.scroll_y == 3
        assert screen.lines[-1].endswith("new line")


async def test_at_the_bottom_a_poll_keeps_following(tmp_path: Path):
    sim = SimServer(tmp_path)
    for i in range(80):
        sim.log(API_UNIT, f"line {i}")
    app = AdminApp(sim)
    async with app.run_test(size=(100, 24)) as pilot:
        screen = await open_logs(pilot)
        view = screen.query_one("#log-view", RichLog)
        sim.log(API_UNIT, "new line")
        await screen.poll()
        await pilot.pause()
        assert view.scroll_y == view.max_scroll_y


async def test_a_failed_poll_shows_a_notice_keeps_lines_and_recovers(tmp_path: Path):
    sim = SimServer(tmp_path)
    sim.log(API_UNIT, "first")
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        screen = await open_logs(pilot)
        shown = screen.lines
        notice = screen.query_one("#log-notice", Static)
        assert not notice.display
        real = sim.journal
        failing = True

        async def journal(units, **kwargs):
            if failing:
                raise ServerError("journalctl failed", "boom")
            return await real(units, **kwargs)

        sim.journal = journal  # type: ignore[method-assign]
        sim.log(API_UNIT, "second")
        await screen.poll()
        await pilot.pause()
        assert notice.display and text_of(app, "#log-notice") == UNREADABLE_TEXT
        assert screen.lines == shown
        failing = False
        await screen.poll()  # the cursor was kept, so the missed line arrives now
        await pilot.pause()
        assert not notice.display
        assert screen.lines[-1].endswith("second") and len(screen.lines) == len(shown) + 1


async def test_errors_only_applies_to_polled_lines(tmp_path: Path):
    sim = SimServer(tmp_path)
    sim.log(API_UNIT, "ERROR:    old")
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        screen = await open_logs(pilot)
        await pilot.click("#log-errors")
        await settle(pilot)
        count = len(screen.lines)
        sim.log(API_UNIT, "INFO:     fine")
        sim.log(API_UNIT, "ERROR:    broken")
        await screen.poll()
        added = screen.lines[count:]
        assert len(added) == 1 and added[0].endswith("ERROR:    broken")


async def test_errors_only_finds_an_error_older_than_the_newest_500_lines(tmp_path: Path):
    sim = SimServer(tmp_path)
    sim.log(API_UNIT, "ERROR:    this morning")
    for i in range(600):
        sim.log(API_UNIT, f"INFO:     GET /api/market/{i} 200")
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        screen = await open_logs(pilot)
        assert len(screen.lines) == 500
        assert app.screen.query_one("#log-limit").display
        assert text_of(app, "#log-limit") == LIMIT_TEXT == "Showing the newest 500 lines."
        await pilot.click("#log-errors")
        await settle(pilot)
        assert [ln.split("  ", 1)[1] for ln in screen.lines] == ["ERROR:    this morning"]
        assert not app.screen.query_one("#log-limit").display
        count = len(screen.lines)
        await screen.poll()  # follows from the newest line, not from the error
        assert len(screen.lines) == count
        sim.log(API_UNIT, "ERROR:    just now")
        await screen.poll()
        assert screen.lines[-1].endswith("ERROR:    just now") and len(screen.lines) == count + 1


async def test_an_error_logged_during_an_errors_only_reload_shows_once(tmp_path: Path):
    sim = SimServer(tmp_path)
    sim.log(API_UNIT, "INFO:     fine")
    app = AdminApp(sim)
    async with app.run_test(size=(100, 30)) as pilot:
        screen = await open_logs(pilot)
        real = sim.journal

        async def journal(units, **kwargs):
            if kwargs.get("errors_only"):
                sim.log(API_UNIT, "ERROR:    between the two reads")
            return await real(units, **kwargs)

        sim.journal = journal  # type: ignore[method-assign]
        await pilot.click("#log-errors")
        await settle(pilot)
        sim.journal = real  # type: ignore[method-assign]
        await screen.poll()
        assert [ln.split("  ", 1)[1] for ln in screen.lines] == ["ERROR:    between the two reads"]
        sim.log(API_UNIT, "ERROR:    later")
        await screen.poll()
        assert screen.lines[-1].endswith("ERROR:    later") and len(screen.lines) == 2


async def test_layout_with_the_limit_line_fits_80_by_24(tmp_path: Path):
    sim = SimServer(tmp_path)
    for i in range(600):
        sim.log(API_UNIT, f"line {i}")
    app = AdminApp(sim)
    async with app.run_test(size=(80, 24)) as pilot:
        await open_logs(pilot)
        for selector in ("#log-limit", "#log-view"):
            region = app.screen.query_one(selector).region
            assert region.width > 0 and region.height > 0, selector
            assert region.right <= 80 and region.bottom <= 24, selector
        assert app.screen.query_one("#log-view", RichLog).region.height >= 8
