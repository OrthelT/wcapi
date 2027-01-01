"""One replica per market, opened by market key, and the SDE replica they share."""

from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from wcapi.config import Settings
from wcapi.db.session import make_engine, make_sessionmaker
from wcapi.markets import PRIMARY, Market


class UnknownMarket(Exception):
    pass


class MarketNotReady(Exception):
    pass


def replica_ready(path: Path) -> bool:
    """Whether wcapi-sync has finished the first download of the replica at `path`. The database
    file exists at its full size while the download is still running; Turso writes the `-info`
    file when it is done. Opening the database earlier could disturb the download."""
    return path.with_name(f"{path.name}-info").exists()


class MarketDatabases:
    """Sessions for each market's replica.

    A market other than the primary one may have no replica yet: its Turso Cloud settings can be
    missing, or its first download still running. That must not stop the API, so it is checked on
    each request, and the market is served as soon as its replica is there.
    """

    def __init__(self, settings: Settings, markets: dict[str, Market]) -> None:
        self.markets = markets
        self._replicas = {
            key: settings.market_replica_path(market)
            for key, market in markets.items()
            if key != PRIMARY
        }
        self._sde_replica = settings.sde_replica_path
        # Creating an engine does not open the database.
        self.primary_engine = make_engine(settings.database_url)
        self._engines = {PRIMARY: self.primary_engine} | {
            key: make_engine(f"sqlite+aioturso:///{path}") for key, path in self._replicas.items()
        }
        self._sessionmakers = {key: make_sessionmaker(e) for key, e in self._engines.items()}
        self._sde_engine = make_engine(f"sqlite+aioturso:///{self._sde_replica}")
        self._sde_sessionmaker = make_sessionmaker(self._sde_engine)

    def session(self, market: str) -> AsyncSession:
        """Raises UnknownMarket or MarketNotReady; the message is meant for the caller."""
        if market not in self._sessionmakers:
            known = ", ".join(f"{key} ({m.name})" for key, m in self.markets.items())
            raise UnknownMarket(f"Unknown market {market!r}. Markets: {known}")
        replica = self._replicas.get(market)
        if replica is not None and not replica_ready(replica):
            raise MarketNotReady(f"Market {market} has no data yet. Try again later.")
        return self._sessionmakers[market]()

    def sde_session(self) -> AsyncSession | None:
        """A session on the SDE replica, or None while there is none. Like a market other than the
        primary one, it can be missing and is used as soon as it is there."""
        return self._sde_sessionmaker() if replica_ready(self._sde_replica) else None

    async def dispose(self) -> None:
        for engine in (*self._engines.values(), self._sde_engine):
            await engine.dispose()
