"""The doctrine Hit List MCP tool (requires the `DOCTRINES` feature)."""

from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from wcapi.api import schemas
from wcapi.api.routers import hit_list
from wcapi.markets import PRIMARY
from wcapi.mcp.auth import current_databases, open_session
from wcapi.mcp.tools._common import MarketKey, clamp, gated_tool

MAX_ITEMS = 1000


def register(mcp: FastMCP) -> None:
    tool = gated_tool(mcp, "DOCTRINES")

    @tool
    async def get_hit_list(
        doctrine_id: int | None = None,
        fit_id: int | None = None,
        type_ids: list[int] | None = None,
        search: str | None = None,
        categories: list[str] | None = None,
        coverage_days: Annotated[
            int, Field(ge=1, le=hit_list.MAX_COVERAGE_DAYS)
        ] = hit_list.DEFAULT_COVERAGE_DAYS,
        show: hit_list.Show = "needs",
        source: hit_list.Source = "all",
        urgency: hit_list.Urgency = "all",
        basis: schemas.HitListBasis = "max",
        include_fits: bool = False,
        limit: int = 25,
        market: MarketKey = PRIMARY,
    ) -> dict[str, Any]:
        """The doctrine Hit List: what to build or buy so that the market reaches its doctrine
        targets and holds `coverage_days` of sales. It is the Hit List page of the market app.

        Each item has `need_target` (units missing to reach `target_qty`, the largest
        fit_qty × target among the fits that use it), `need_coverage` (units missing to hold
        `coverage_days` of sales at the 30-day average) and `buy_qty`, the quantity to restock.
        `stock` counts interchangeable faction modules together. Items come lowest `target_pct`
        first; `limit` is clamped to 1..1000, and `total_items` counts every item that matches.
        A restock list for EVE Multibuy is one `type_name<TAB>buy_qty` line per item with
        `buy_qty` above 0.

        Filters, which must all match:
        - `doctrine_id`, `fit_id`: only the fits of one doctrine, or one fit (IDs from
          list_doctrines).
        - `type_ids`: only these items. `search`: item name contains this text.
        - `categories`: category names, such as "Ship", "Module", "Charge", "Drone".
        - `show`: "needs" = below target or under `coverage_days` of stock; "target" = below
          target; "coverage" = under `coverage_days` of stock; "all" = every item.
        - `source`: "buildable" = `is_buildable` true (build it); "faction_meta" = false (import
          it: faction, deadspace and named meta items).
        - `urgency`: stock as a share of `target_qty`. "critical" = below 20%; "understocked" =
          below 80%; "healthy" = 80% or more.

        `basis` sets `buy_qty`: "target" = `need_target`, "coverage" = `need_coverage`, "max" =
        the larger of both. `include_fits=True` adds `fits` to each item: every fit that uses it,
        with its doctrines, how many fits the item's stock supplies (`fits_supplied`) and how
        many complete fits the market supports (`fits_available`); ask for few items with it.
        `summary` counts the items that match every filter except `show`. When `sales_known` is
        false, `need_coverage` is null and `buy_qty` is `need_target`.
        """
        filters = hit_list.HitListFilters(
            doctrine_id=doctrine_id,
            fit_id=fit_id,
            type_ids=type_ids or (),
            search=search,
            categories=categories or (),
            coverage_days=coverage_days,
            show=show,
            source=source,
            urgency=urgency,
            basis=basis,
            include_fits=include_fits,
        )
        async with open_session(market) as session:
            try:
                body = await hit_list.read_hit_list(session, current_databases(), market, filters)
            except hit_list.HitListUnavailable as exc:
                raise ValueError(str(exc)) from None
        returned = body.items[: clamp(limit, 1, MAX_ITEMS)]
        return {
            **body.model_dump(mode="json", exclude={"items"}),
            "total_items": len(body.items),
            "returned": len(returned),
            "items": [item.model_dump(mode="json") for item in returned],
        }
