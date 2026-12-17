"""Sync entry point: `uv run wcapi-sync`. Pulls Turso Cloud changes into the local replica.

Separate process from the API. Plain synchronous code: pyturso's sync connection is blocking and
this process does nothing else.
"""

import logging
import time
from collections.abc import Callable
from typing import Protocol

import turso.sync

from wcapi.config import Settings, get_settings
from wcapi.db.session import TURSO_FEATURES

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


def sync_forever(
    settings: Settings,
    connect: Connect = connect_replica,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Pull and checkpoint, then wait `sync_interval_minutes`. Never returns.

    pyturso's sync engine does not checkpoint the WAL by itself, so without the checkpoint the
    -wal file grows with every pull. A checkpoint after an unchanged pull is cheap, and it shrinks a
    WAL left large by an earlier run.

    Errors are logged and retried on the next iteration with a fresh connection, so a network
    outage or a Turso Cloud restart does not stop the process.
    """
    if not settings.turso_url:
        raise SystemExit("WCAPI_TURSO_URL is not set")
    token = settings.turso_auth_token.get_secret_value() if settings.turso_auth_token else ""
    if not token:
        raise SystemExit("WCAPI_TURSO_AUTH_TOKEN is not set")
    delay = settings.sync_interval_minutes * 60
    conn: SyncConnection | None = None
    while True:
        if conn is None:
            try:
                # The first connect to an empty path bootstraps the full database.
                conn = connect(settings.replica_path, settings.turso_url, token)
            except Exception:
                log.exception("connect failed")
        if conn is not None:
            started = time.monotonic()
            try:
                changed = conn.pull()
                log.info("pull ok changed=%s in %.1fs", changed, time.monotonic() - started)
            except Exception:
                log.exception("pull failed; reconnecting next iteration")
                try:
                    conn.close()
                except Exception:
                    log.exception("close after failed pull also failed")
                conn = None
            else:
                _checkpoint(conn)
        sleep(delay)


def _checkpoint(conn: SyncConnection) -> None:
    # A failed checkpoint (for example while API readers hold the WAL) leaves the replica correct,
    # so keep the connection and try again after the next pull.
    started = time.monotonic()
    try:
        conn.checkpoint()
        log.info("checkpoint ok in %.1fs", time.monotonic() - started)
    except Exception:
        log.exception("checkpoint failed; retrying after the next pull")


def run() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    try:
        sync_forever(get_settings())
    except KeyboardInterrupt:
        pass
