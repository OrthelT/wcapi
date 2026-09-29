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
