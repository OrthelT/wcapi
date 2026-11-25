"""Our public API shapes. Deliberately independent of ESI's response shapes."""

import datetime as dt

from pydantic import BaseModel, Field


class Region(BaseModel):
    region_id: int
    name: str


class RegionList(BaseModel):
    fetched_at: dt.datetime | None = Field(
        description="When the newest underlying data was fetched from ESI (UTC)."
    )
    regions: list[Region]


class HistoryDay(BaseModel):
    date: dt.date
    average: float
    highest: float
    lowest: float
    order_count: int
    volume: int


class MarketHistory(BaseModel):
    region_id: int
    type_id: int
    fetched_at: dt.datetime = Field(description="When this data was fetched from ESI (UTC).")
    history: list[HistoryDay]


# --- Replica-backed API -------------------------------------------------------------------
# Timestamps are UTC. `updated_at` is when mkts_backend last refreshed the source table
# (from its updatelog), or null if it has never been logged.

UPDATED_AT = "When mkts_backend last refreshed the source table (UTC)."


class TableFreshness(BaseModel):
    table: str
    updated_at: dt.datetime


class Freshness(BaseModel):
    tables: list[TableFreshness]


class TypeInfo(BaseModel):
    type_id: int
    type_name: str
    group_id: int
    group_name: str
    category_id: int
    category_name: str


class MarketStat(TypeInfo):
    price: float = Field(description="Current lowest sell price in the market.")
    min_price: float
    avg_price: float
    avg_volume: float = Field(description="Average daily volume traded.")
    total_volume_remain: int = Field(description="Units on sale in the market.")
    days_remaining: float = Field(description="Days of stock at the average daily volume.")


class MarketStatList(BaseModel):
    updated_at: dt.datetime | None = Field(description=UPDATED_AT)
    items: list[MarketStat]


class JitaPrice(BaseModel):
    sell_price: float | None
    buy_price: float | None
    updated_at: dt.datetime | None


class MarketStatDetail(MarketStat):
    updated_at: dt.datetime | None = Field(description=UPDATED_AT)
    jita: JitaPrice | None = Field(description="Jita prices, or null if not tracked.")


class Order(BaseModel):
    order_id: int
    price: float
    volume_remain: int
    issued: dt.datetime
    duration: int = Field(description="Order duration in days.")


class OrderBook(BaseModel):
    type_id: int
    updated_at: dt.datetime | None = Field(description=UPDATED_AT)
    sell: list[Order] | None = Field(
        description="Sell orders, cheapest first; null if not requested with `side`."
    )
    buy: list[Order] | None = Field(
        description="Buy orders, highest first; null if not requested with `side`."
    )


class ReplicaHistoryDay(BaseModel):
    date: dt.date
    average: float
    volume: int
    highest: float
    lowest: float
    order_count: int


class ReplicaHistory(BaseModel):
    type_id: int
    updated_at: dt.datetime | None = Field(description=UPDATED_AT)
    history: list[ReplicaHistoryDay] = Field(description="Oldest first.")


class Watchlist(BaseModel):
    items: list[TypeInfo]


class FitStatus(BaseModel):
    fit_id: int
    fit_name: str
    ship_type_id: int
    ship_name: str
    target: int | None = Field(description="Stock target from ship_targets; null if none set.")
    fits_on_mkt: int | None = Field(
        description="Complete fits the market stock supports (the scarcest item decides)."
    )
    readiness_pct: int | None = Field(
        description="fits_on_mkt as a percent of target, capped at 100; null without a target."
    )


class DoctrineFit(FitStatus):
    market_flag: str | None
    friendly_name: str | None


class Doctrine(BaseModel):
    doctrine_id: int
    name: str
    lead_ship_type_id: int | None
    fits: list[DoctrineFit]


class DoctrineList(BaseModel):
    updated_at: dt.datetime | None = Field(description=UPDATED_AT)
    doctrines: list[Doctrine]


class FitItem(BaseModel):
    type_id: int
    type_name: str
    fit_qty: int = Field(description="Units of this item in one fit.")
    fits_on_mkt: int = Field(description="Complete fits this item's market stock supports.")
    total_stock: int
    price: float | None
    avg_vol: float | None
    days: float | None = Field(description="Days of stock at the average daily volume.")
    group_name: str | None
    category_name: str | None


class DoctrineFitDetail(DoctrineFit):
    items: list[FitItem]


class DoctrineDetail(BaseModel):
    updated_at: dt.datetime | None = Field(description=UPDATED_AT)
    doctrine_id: int
    name: str
    lead_ship_type_id: int | None
    fits: list[DoctrineFitDetail]


class FitDoctrine(BaseModel):
    doctrine_id: int
    doctrine_name: str
    market_flag: str | None
    friendly_name: str | None


class FitDetail(FitStatus):
    updated_at: dt.datetime | None = Field(description=UPDATED_AT)
    doctrines: list[FitDoctrine]
    items: list[FitItem]
