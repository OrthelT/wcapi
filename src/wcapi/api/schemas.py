"""Our public API shapes. Deliberately independent of the upstream table layout."""

import datetime as dt
from typing import Literal

from pydantic import BaseModel, Field

# Timestamps are UTC. `updated_at` is when mkts_backend last refreshed the source table
# (from its updatelog), or null if it has never been logged.

UPDATED_AT = "When mkts_backend last refreshed the source table (UTC)."


class Market(BaseModel):
    market: str = Field(description="Pass this as `market` to read this market's data.")
    name: str
    short_name: str
    region_id: int
    system_id: int
    structure_id: int


class MarketList(BaseModel):
    markets: list[Market]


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
    price: float = Field(description="5th-percentile sell price in the market.")
    min_price: float = Field(description="Current lowest sell order price in the market.")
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


class HistoryDay(BaseModel):
    date: dt.date
    average: float
    volume: int
    highest: float
    lowest: float
    order_count: int


class MarketHistory(BaseModel):
    type_id: int
    updated_at: dt.datetime | None = Field(description=UPDATED_AT)
    history: list[HistoryDay] = Field(description="Oldest first.")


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


HitListBasis = Literal["max", "target", "coverage"]
HitListUrgency = Literal["critical", "understocked", "healthy"]


class HitListShip(BaseModel):
    ship_name: str
    fits_available: int | None = Field(
        description=(
            "Complete fits the market stock supports, counted across every item of the fit."
        )
    )


class HitListFit(BaseModel):
    fit_id: int
    fit_name: str
    ship_type_id: int
    ship_name: str
    doctrines: list[FitDoctrine]
    fit_qty: int = Field(description="Units of the item in one fit.")
    target: int = Field(description="Stock target of the fit, from ship_targets.")
    required_qty: int = Field(description="fit_qty × target.")
    fits_supplied: int | None = Field(description="Fits the item's stock supplies alone.")
    fits_available: int | None = Field(
        description=(
            "Complete fits the market stock supports, counted across every item of the fit."
        )
    )
    cover_pct: float | None = Field(
        description="fits_supplied as a percent of target, capped at 100; null when target is 0."
    )


class HitListItem(BaseModel):
    type_id: int
    type_name: str
    group_name: str | None
    category_name: str | None
    is_buildable: bool | None = Field(
        description=(
            "true: a blueprint makes the item. false: it cannot be built, such as faction, "
            "deadspace and named meta items. null: unknown."
        )
    )
    urgency: HitListUrgency | None = Field(
        description=(
            "critical: target_pct below 20. understocked: below 80. healthy: 80 or more. "
            "null when target_pct is null."
        )
    )
    stock: int = Field(
        description="Units on sale in the market, including interchangeable faction modules."
    )
    target_qty: int = Field(
        description="Largest required_qty (fit_qty × target) among the fits in scope."
    )
    target_pct: float | None = Field(
        description="stock as a percent of target_qty; null when target_qty is 0."
    )
    days_remaining: float | None = Field(
        description=(
            "stock ÷ 30-day average daily sales; null when the item had no sales in the last "
            "30 days, or when sales are unknown."
        )
    )
    need_target: int = Field(description="Units missing to reach target_qty.")
    need_coverage: int | None = Field(
        description=(
            "Units missing to hold coverage_days of sales at the 30-day average; null when "
            "sales are unknown."
        )
    )
    buy_qty: int = Field(description="Units to build or buy, chosen by `basis`.")
    fit_count: int = Field(description="Fits in scope that use the item.")
    ships: list[HitListShip] = Field(
        description="Ships whose fits use the item, largest required_qty first."
    )
    fits: list[HitListFit] | None = Field(
        description=(
            "Every fit in scope that uses the item, largest required_qty first; null unless "
            "requested with `include_fits`."
        )
    )


class HitListSummary(BaseModel):
    """Counts of the items that match every filter except `show`."""

    items: int
    below_target: int = Field(description="Items with less stock than target_qty.")
    under_coverage: int | None = Field(
        description="Items whose stock lasts fewer than coverage_days; null when sales are unknown."
    )
    out_of_stock: int = Field(description="Items with no units on sale.")


class HitList(BaseModel):
    updated_at: dt.datetime | None = Field(
        description="When mkts_backend last refreshed marketstats, the source of stock (UTC)."
    )
    coverage_days: int
    basis: HitListBasis = Field(
        description="The basis of buy_qty. `target` when sales are unknown, whatever was asked."
    )
    sales_known: bool = Field(
        description=(
            "false when market_history has no sales in the last 30 days for any doctrine item: "
            "days_remaining and need_coverage are then null."
        )
    )
    buildable_known: bool = Field(
        description=(
            "false when the server has no SDE data: is_buildable is then null for every item, "
            "and `source` other than `all` matches nothing."
        )
    )
    summary: HitListSummary
    items: list[HitListItem] = Field(
        description="Lowest target_pct first, then largest need. Filtered by `show`."
    )
