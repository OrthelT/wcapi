import datetime as dt

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from wcapi.api.caching import utc_or_none
from wcapi.db import replica

# updatelog rows for the tables the API serves; upstream also logs tables we don't serve.
SERVED_TABLES = ("doctrines", "jita_prices", "market_history", "marketorders", "marketstats")


async def updated_at(session: AsyncSession, table: str) -> dt.datetime | None:
    value = await session.scalar(
        select(replica.UpdateLog.timestamp).where(replica.UpdateLog.table_name == table)
    )
    return utc_or_none(value)
