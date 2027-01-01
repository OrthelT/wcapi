"""Sync entry point: `uv run wcapi-sync`. Pulls Turso Cloud changes into the local replica of each
market's database and of the SDE database.

Separate process from the API. Plain synchronous code: pyturso's sync connection is blocking and
this process does nothing else.
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

import turso.sync

from wcapi.config import Settings, get_settings
from wcapi.db.session import TURSO_FEATURES
from wcapi.markets import PRIMARY, load_markets

log = logging.getLogger("wcapi.sync")


class SyncConnection(Protocol):
    def pull(self) -> bool: ...
    def checkpoint(self) -> None: ...
    def close(self) -> None: ...


Connect = Callable[[str, str, str], SyncConnection]


def connect_replica(path: str, remote_url: str, auth_token: str) -> SyncConnection:
    # multiprocess_wal lets the API processes open the replica while this one holds it.
    return turso.sync.connect(
        path, remote_url, auth_token=auth_token, experimental_features=TURSO_FEATURES
    )


@dataclass
class Source:
    """A Turso Cloud database and the replica it is pulled into."""

    # How log lines name it: "market=<key>", or "database=sde".
    label: str
    replica_path: str
    url: str
    token: str = field(repr=False)
    conn: SyncConnection | None = None


def market_sources(settings: Settings) -> list[Source]:
    """The primary market first. It must be configured; any other market without Turso Cloud
    settings is left out, so a server without them keeps serving the primary market."""
    if not settings.turso_url:
        raise SystemExit("WCAPI_TURSO_URL is not set")
    token = settings.turso_auth_token.get_secret_value() if settings.turso_auth_token else ""
    if not token:
        raise SystemExit("WCAPI_TURSO_AUTH_TOKEN is not set")
    sources = [Source(f"market={PRIMARY}", settings.replica_path, settings.turso_url, token)]
    for key, market in load_markets(settings.markets_file).items():
        if key == PRIMARY:
            continue
        url, secret = settings.market_turso_source(market)
        token = secret.get_secret_value()
        if url and token:
            path = str(settings.market_replica_path(market))
            sources.append(Source(f"market={key}", path, url, token))
        else:
            log.warning(
                "not syncing market=%s: set %s and %s",
                key,
                market.turso_url_env,
                market.turso_token_env,
            )
    return sources


def sde_source(settings: Settings) -> Source | None:
    """The SDE database, or None without its Turso Cloud settings: it is optional, like a market
    other than the primary one."""
    url = settings.sde_turso_url
    token = (
        settings.sde_turso_auth_token.get_secret_value() if settings.sde_turso_auth_token else ""
    )
    if url and token:
        return Source("database=sde", str(settings.sde_replica_path), url, token)
    log.warning("not syncing database=sde: set WCAPI_SDE_TURSO_URL and WCAPI_SDE_TURSO_AUTH_TOKEN")
    return None


def sync_forever(
    settings: Settings,
    connect: Connect = connect_replica,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Pull and checkpoint each database in turn, then wait `sync_interval_minutes`. Never returns.

    pyturso's sync engine does not checkpoint the WAL by itself, so without the checkpoint the
    -wal file grows with every pull. A checkpoint after an unchanged pull is cheap, and it shrinks a
    WAL left large by an earlier run.

    Errors are logged and retried on the next iteration with a fresh connection, so a network
    outage or a Turso Cloud restart does not stop the process, and one database's errors do
    not affect the others.
    """
    sources = market_sources(settings)
    # Last, so that its first download does not delay the markets.
    if sde := sde_source(settings):
        sources.append(sde)
    delay = settings.sync_interval_minutes * 60
    while True:
        for source in sources:
            _pull(source, connect)
        sleep(delay)


def _pull(source: Source, connect: Connect) -> None:
    label = source.label
    if source.conn is None:
        try:
            # The first connect to an empty path bootstraps the full database.
            source.conn = connect(source.replica_path, source.url, source.token)
        except Exception:
            log.exception("connect failed %s", label)
            return
    started = time.monotonic()
    try:
        changed = source.conn.pull()
        # The admin tool looks for the primary market's line (PULL_OK in admin/health.py).
        log.info("pull ok %s changed=%s in %.1fs", label, changed, time.monotonic() - started)
    except Exception:
        log.exception("pull failed %s; reconnecting next iteration", label)
        try:
            source.conn.close()
        except Exception:
            log.exception("close after failed pull also failed %s", label)
        source.conn = None
    else:
        _checkpoint(label, source.conn)


def _checkpoint(label: str, conn: SyncConnection) -> None:
    # A failed checkpoint (for example while API readers hold the WAL) leaves the replica correct,
    # so keep the connection and try again after the next pull.
    started = time.monotonic()
    try:
        conn.checkpoint()
        log.info("checkpoint ok %s in %.1fs", label, time.monotonic() - started)
    except Exception:
        log.exception("checkpoint failed %s; retrying after the next pull", label)


def run() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    try:
        sync_forever(get_settings())
    except KeyboardInterrupt:
        pass
