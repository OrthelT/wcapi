import datetime as dt

from sqlalchemy import BigInteger, DateTime, Float, Integer, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """All timestamps are naive UTC (SQLite has no tz-aware type)."""


class EsiResource(Base):
    """Cache-validation state for one fetched ESI URL (keyed by path + query)."""

    __tablename__ = "esi_resource"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    etag: Mapped[str | None] = mapped_column(String)
    last_modified: Mapped[str | None] = mapped_column(String)
    expires: Mapped[dt.datetime | None] = mapped_column(DateTime())
    fetched_at: Mapped[dt.datetime] = mapped_column(DateTime())


class Region(Base):
    __tablename__ = "region"

    region_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str | None] = mapped_column(String)
    fetched_at: Mapped[dt.datetime] = mapped_column(DateTime())


class MarketHistory(Base):
    __tablename__ = "market_history"

    region_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    type_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    date: Mapped[dt.date] = mapped_column(primary_key=True)
    average: Mapped[float] = mapped_column(Float)
    highest: Mapped[float] = mapped_column(Float)
    lowest: Mapped[float] = mapped_column(Float)
    order_count: Mapped[int] = mapped_column(BigInteger)
    volume: Mapped[int] = mapped_column(BigInteger)
    fetched_at: Mapped[dt.datetime] = mapped_column(DateTime())
