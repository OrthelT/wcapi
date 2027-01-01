"""Read-only models for the replica of one market's database. Every market has the same tables.

mkts_backend owns this schema and writes it to Turso Cloud; wcapi only reads the local replica.
The models use their own metadata so nothing here runs `create_all` against the replica.
They map only the columns the API reads. tests/fixtures/replica_schema.sql holds the upstream DDL.

All timestamps are naive UTC stored as text ('YYYY-MM-DD HH:MM:SS.ffffff').
"""

import datetime as dt

from sqlalchemy import Boolean, DateTime, Float, Integer, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class ReplicaBase(DeclarativeBase):
    pass


class UpdateLog(ReplicaBase):
    """When mkts_backend last refreshed each table."""

    __tablename__ = "updatelog"

    table_name: Mapped[str] = mapped_column(String, primary_key=True)
    timestamp: Mapped[dt.datetime] = mapped_column(DateTime())


class MarketStat(ReplicaBase):
    """Current market summary for one type."""

    __tablename__ = "marketstats"

    type_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    type_name: Mapped[str] = mapped_column(String)
    group_id: Mapped[int] = mapped_column(Integer)
    group_name: Mapped[str] = mapped_column(String)
    category_id: Mapped[int] = mapped_column(Integer)
    category_name: Mapped[str] = mapped_column(String)
    price: Mapped[float] = mapped_column(Float)
    min_price: Mapped[float] = mapped_column(Float)
    avg_price: Mapped[float] = mapped_column(Float)
    avg_volume: Mapped[float] = mapped_column(Float)
    total_volume_remain: Mapped[int] = mapped_column(Integer)
    days_remaining: Mapped[float] = mapped_column(Float)
    last_update: Mapped[dt.datetime] = mapped_column(DateTime())


class MarketOrder(ReplicaBase):
    __tablename__ = "marketorders"

    order_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    is_buy_order: Mapped[bool] = mapped_column(Boolean)
    type_id: Mapped[int] = mapped_column(Integer)
    type_name: Mapped[str] = mapped_column(String)
    price: Mapped[float] = mapped_column(Float)
    volume_remain: Mapped[int] = mapped_column(Integer)
    issued: Mapped[dt.datetime] = mapped_column(DateTime())
    duration: Mapped[int] = mapped_column(Integer)


class MarketHistory(ReplicaBase):
    """Daily market history. Upstream stores `type_id` as text: compare with str(type_id)."""

    __tablename__ = "market_history"

    date: Mapped[dt.datetime] = mapped_column(DateTime(), primary_key=True)
    type_id: Mapped[str] = mapped_column(String, primary_key=True)
    type_name: Mapped[str] = mapped_column(String)
    average: Mapped[float] = mapped_column(Float)
    volume: Mapped[int] = mapped_column(Integer)
    highest: Mapped[float] = mapped_column(Float)
    lowest: Mapped[float] = mapped_column(Float)
    order_count: Mapped[int] = mapped_column(Integer)


class JitaPrice(ReplicaBase):
    __tablename__ = "jita_prices"

    type_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sell_price: Mapped[float | None] = mapped_column(Float)
    buy_price: Mapped[float | None] = mapped_column(Float)
    last_updated: Mapped[dt.datetime | None] = mapped_column(DateTime())


class WatchlistItem(ReplicaBase):
    __tablename__ = "watchlist"

    type_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    type_name: Mapped[str] = mapped_column(String)
    group_id: Mapped[int] = mapped_column(Integer)
    group_name: Mapped[str] = mapped_column(String)
    category_id: Mapped[int] = mapped_column(Integer)
    category_name: Mapped[str] = mapped_column(String)


class DoctrineFit(ReplicaBase):
    """Membership of a fit in a doctrine. One fit can belong to several doctrines.

    `target` here is not authoritative; use ShipTarget.
    """

    __tablename__ = "doctrine_fits"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    doctrine_id: Mapped[int] = mapped_column(Integer)
    doctrine_name: Mapped[str] = mapped_column(String)
    fit_id: Mapped[int] = mapped_column(Integer)
    fit_name: Mapped[str] = mapped_column(String)
    ship_type_id: Mapped[int] = mapped_column(Integer)
    ship_name: Mapped[str] = mapped_column(String)
    market_flag: Mapped[str | None] = mapped_column(String)
    friendly_name: Mapped[str | None] = mapped_column(String)


class DoctrineItem(ReplicaBase):
    """One item of one fit with its market stock (the upstream `doctrines` table)."""

    __tablename__ = "doctrines"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    fit_id: Mapped[int] = mapped_column(Integer)
    ship_id: Mapped[int] = mapped_column(Integer)
    ship_name: Mapped[str] = mapped_column(String)
    hulls: Mapped[int | None] = mapped_column(Integer)
    type_id: Mapped[int] = mapped_column(Integer)
    type_name: Mapped[str] = mapped_column(String)
    fit_qty: Mapped[int] = mapped_column(Integer)
    # How many complete fits the market stock of this item supports. Upstream stores a mix of
    # integers and reals.
    fits_on_mkt: Mapped[float] = mapped_column(Float)
    total_stock: Mapped[int] = mapped_column(Integer)
    price: Mapped[float | None] = mapped_column(Float)
    avg_vol: Mapped[float | None] = mapped_column(Float)
    days: Mapped[float | None] = mapped_column(Float)
    group_id: Mapped[int | None] = mapped_column(Integer)
    group_name: Mapped[str | None] = mapped_column(String)
    category_id: Mapped[int | None] = mapped_column(Integer)
    category_name: Mapped[str | None] = mapped_column(String)
    timestamp: Mapped[dt.datetime | None] = mapped_column(DateTime())


class ShipTarget(ReplicaBase):
    """Authoritative stock target per fit. A fit without a row has no target; never default it.

    `created_at` is not mapped: upstream stores it in several text formats.
    """

    __tablename__ = "ship_targets"

    fit_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    fit_name: Mapped[str] = mapped_column(String)
    ship_id: Mapped[int] = mapped_column(Integer)
    ship_name: Mapped[str] = mapped_column(String)
    ship_target: Mapped[int] = mapped_column(Integer)


class LeadShip(ReplicaBase):
    """Lead ship per doctrine. `doctrine_name` is mojibake upstream; use DoctrineFit's name."""

    __tablename__ = "lead_ships"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    doctrine_id: Mapped[int] = mapped_column(Integer)
    lead_ship: Mapped[int] = mapped_column(Integer)
    fit_id: Mapped[int] = mapped_column(Integer)


class ModuleEquivalent(ReplicaBase):
    """Membership of a faction module in a group of interchangeable modules. The Hit List counts
    the market stock of the whole group as the stock of each member."""

    __tablename__ = "module_equivalents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    equiv_group_id: Mapped[int] = mapped_column(Integer)
    type_id: Mapped[int] = mapped_column(Integer)
