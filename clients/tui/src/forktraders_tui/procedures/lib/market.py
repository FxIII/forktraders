"""Market discovery and cargo selling helpers for ShipProcedures."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from forktraders_tui.procedures.lib.nav import distance, ensure_docked

if TYPE_CHECKING:
    from forktraders_tui.procedures.protocol import ProcedureContext


def _has_marketplace_trait(wp: dict[str, Any]) -> bool:
    for trait in wp.get("traits", []):
        if isinstance(trait, dict) and trait.get("symbol") == "MARKETPLACE":
            return True
    return False


def _market_matches_good(
    market: dict[str, Any] | None,
    *,
    buying_symbol: str | None = None,
    selling_symbol: str | None = None,
) -> bool:
    if not isinstance(market, dict):
        return False
    if buying_symbol:
        # Market buys what is in imports or exchange or tradeGoods.
        for key in ("imports", "exchange", "tradeGoods"):
            if any(
                isinstance(item, dict) and item.get("symbol") == buying_symbol
                for item in market.get(key, [])
            ):
                return True
        return False
    if selling_symbol:
        for key in ("exports", "exchange", "tradeGoods"):
            if any(
                isinstance(item, dict) and item.get("symbol") == selling_symbol
                for item in market.get(key, [])
            ):
                return True
        return False
    return True


def find_nearest_marketplace(
    ship: dict[str, Any],
    waypoints: list[dict[str, Any]],
    *,
    markets: dict[str, dict[str, Any]] | None = None,
    buying_symbol: str | None = None,
    selling_symbol: str | None = None,
) -> dict[str, Any] | None:
    """Find the nearest `MARKETPLACE` waypoint, optionally preferring known good matches."""
    current_sym = str(ship.get("nav", {}).get("waypointSymbol") or "")
    wp_by_sym = {str(w.get("symbol") or ""): w for w in waypoints if w.get("symbol")}
    origin = wp_by_sym.get(current_sym)

    candidates = [w for w in waypoints if _has_marketplace_trait(w)]
    if not candidates:
        return None

    def _sort_key(wp: dict[str, Any]) -> tuple[int, float]:
        sym = str(wp.get("symbol") or "")
        market = markets.get(sym) if markets else None
        if buying_symbol or selling_symbol:
            match_rank = (
                0
                if _market_matches_good(
                    market,
                    buying_symbol=buying_symbol,
                    selling_symbol=selling_symbol,
                )
                else 1
            )
        else:
            match_rank = 0
        dist = distance(origin, wp) if origin is not None else 0.0
        return (match_rank, dist)

    return min(candidates, key=_sort_key)


def sellable_cargo(
    ship: dict[str, Any],
    market: dict[str, Any] | None = None,
    *,
    keep_symbols: set[str] | None = None,
) -> list[tuple[str, int]]:
    """Return `(symbol, units)` pairs from `ship` cargo eligible for selling."""
    keep = keep_symbols or set()
    accepted: set[str] | None = None
    if isinstance(market, dict):
        goods = set()
        for key in ("imports", "exchange", "tradeGoods"):
            for item in market.get(key, []):
                if isinstance(item, dict) and item.get("symbol"):
                    goods.add(str(item["symbol"]))
        if goods:
            accepted = goods

    items: list[tuple[str, int]] = []
    for item in ship.get("cargo", {}).get("inventory", []):
        if not isinstance(item, dict):
            continue
        sym = str(item.get("symbol") or "")
        units = int(item.get("units") or 0)
        if not sym or units <= 0 or sym in keep:
            continue
        if accepted is not None and sym not in accepted:
            continue
        items.append((sym, units))
    return items


async def sell_cargo(
    ctx: ProcedureContext,
    *,
    keep_symbols: set[str] | None = None,
) -> list[tuple[str, int]]:
    """Dock at the current waypoint and sell all matching cargo items."""
    if not await ensure_docked(ctx):
        return []
    wp_sym = str(ctx.ship.get("nav", {}).get("waypointSymbol") or "")
    market = ctx.markets.get(wp_sym)
    to_sell = sellable_cargo(ctx.ship, market, keep_symbols=keep_symbols)
    sold: list[tuple[str, int]] = []
    for sym, units in to_sell:
        await ctx.sell(sym, units)
        sold.append((sym, units))
    return sold
