"""Autonomous gas-giant siphoner procedure (editable user script)."""

from __future__ import annotations

from typing import Any

from forktraders_tui.events import ApiErrorEvent, CooldownReady, ShipArrived, TuiEvent
from forktraders_tui.procedures.lib import (
    cargo_free,
    distance,
    ensure_in_orbit,
    find_nearest_marketplace,
    is_stripped,
    navigate_with_recovery,
    refuel_if_needed,
    sell_cargo,
)
from forktraders_tui.procedures.protocol import ProcedureContext


class AutoSiphoner:
    """Siphons nearest gas giant, sells cargo at nearest market & refuels."""

    name = "auto_siphoner"

    def __init__(self) -> None:
        self._state = "IDLE"
        self._busy = False

    @property
    def state_label(self) -> str:
        return self._state

    async def on_start(self, ctx: ProcedureContext) -> None:
        ctx.log("auto_siphoner attached")
        await self._advance(ctx)

    async def on_event(self, event: TuiEvent, ctx: ProcedureContext) -> None:
        if isinstance(event, ApiErrorEvent):
            msg = event.message.lower()
            if "cargo" in msg and "full" in msg:
                self._state = "SEEK_MARKET"
                await self._advance(ctx)
                return
            if "stripped" in msg or "cooldown" in msg:
                await self._advance(ctx)
                return
            self._state = "ERROR"
            ctx.log(f"Halted on API error: {event.message}", level="ERROR")
            return

        if isinstance(event, (ShipArrived, CooldownReady)):
            await self._advance(ctx)

    async def on_stop(self, ctx: ProcedureContext) -> None:
        self._state = "STOPPED"
        ctx.log("auto_siphoner stopped")

    def _current_waypoint(self, ctx: ProcedureContext) -> dict[str, Any] | None:
        wp_sym = str(ctx.ship.get("nav", {}).get("waypointSymbol") or "")
        return next((w for w in ctx.waypoints if w.get("symbol") == wp_sym), None)

    async def _advance(self, ctx: ProcedureContext) -> None:
        if self._busy:
            return
        self._busy = True
        try:
            if ctx.ship.get("nav", {}).get("status") == "IN_TRANSIT":
                self._state = "IN_TRANSIT"
                return

            if cargo_free(ctx.ship) <= 0:
                await self._go_sell_and_refuel(ctx)
                return

            current_wp = self._current_waypoint(ctx)
            on_gas = (
                current_wp is not None
                and str(current_wp.get("type") or "") == "GAS_GIANT"
                and not is_stripped(current_wp)
            )
            if not on_gas:
                gas_giants = [w for w in ctx.waypoints if w.get("type") == "GAS_GIANT"]
                if not gas_giants:
                    self._state = "NO_SITE"
                    ctx.log("No GAS_GIANT found in system", level="WARNING")
                    return
                site = (
                    min(gas_giants, key=lambda w: distance(current_wp, w))
                    if current_wp is not None
                    else gas_giants[0]
                )
                target = str(site["symbol"])
                self._state = f"NAV->{target}"
                await navigate_with_recovery(ctx, target)
                return

            if ctx.remaining_cooldown_seconds() > 0:
                self._state = "COOLDOWN"
                return

            await ensure_in_orbit(ctx)
            self._state = "SIPHONING"
            await ctx.siphon()
        finally:
            self._busy = False

    async def _go_sell_and_refuel(self, ctx: ProcedureContext) -> None:
        market = find_nearest_marketplace(ctx.ship, ctx.waypoints)
        if market is None:
            self._state = "NO_MARKET"
            ctx.log("No marketplace found in system", level="WARNING")
            return
        market_sym = str(market["symbol"])
        current_sym = str(ctx.ship.get("nav", {}).get("waypointSymbol") or "")
        if current_sym != market_sym:
            self._state = f"NAV->{market_sym}"
            await navigate_with_recovery(ctx, market_sym)
            return
        self._state = "SELLING"
        await sell_cargo(ctx)
        await refuel_if_needed(ctx)
        self._state = "READY"
