"""Worker entry point: `uv run wcapi-worker`. Separate process from the API."""

import asyncio
import logging
from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from wcapi.config import Settings, get_settings
from wcapi.db.session import init_db, make_engine, make_sessionmaker
from wcapi.worker import jobs
from wcapi.worker.esi import CircuitBreaker, CircuitOpenError, EsiClient

log = logging.getLogger("wcapi.worker")

Job = Callable[[EsiClient, async_sessionmaker[AsyncSession], Settings], Awaitable[None]]


async def run_job(
    name: str,
    job: Job,
    interval_minutes: float,
    settings: Settings,
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """Run `job` repeatedly, waiting `interval_minutes` after each run *finishes* (stagger)."""
    breaker = CircuitBreaker(
        settings.breaker_max_errors,
        settings.breaker_window_seconds,
        settings.breaker_cooldown_seconds,
    )
    esi = EsiClient(settings, breaker)
    try:
        while True:
            delay = interval_minutes * 60
            try:
                await job(esi, maker, settings)
            except CircuitOpenError:
                delay = settings.breaker_cooldown_seconds
                log.error("%s: circuit open, retrying in %.0fs", name, delay)
            except Exception:
                log.exception("%s failed", name)
            await asyncio.sleep(delay)
    finally:
        await esi.aclose()


async def main() -> None:
    settings = get_settings()
    if not settings.esi_contact:
        raise SystemExit("WCAPI_ESI_CONTACT is not set; ESI requires a contact in the User-Agent")
    engine = make_engine(settings.database_url)
    await init_db(engine)
    maker = make_sessionmaker(engine)
    try:
        async with asyncio.TaskGroup() as tg:
            tg.create_task(
                run_job(
                    "regions",
                    jobs.refresh_regions,
                    settings.regions_interval_minutes,
                    settings,
                    maker,
                )
            )
            tg.create_task(
                run_job(
                    "history",
                    jobs.refresh_all_history,
                    settings.history_interval_minutes,
                    settings,
                    maker,
                )
            )
    finally:
        await engine.dispose()


def run() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
