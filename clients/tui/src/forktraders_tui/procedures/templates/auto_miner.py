"""Autonomous asteroid miner procedure (editable user script)."""

from __future__ import annotations

from typing import Any

from forktraders_tui.events import ApiErrorEvent, CooldownReady, ShipArrived, TuiEvent
from forktraders_tui.procedures.lib import (
    cargo_free,
    ensure_in_orbit,
    find_nearest_marketplace,
    has_mount,
    is_stripped,
    navigate_with_recovery,
    pick_best_asteroid,
    pick_best_survey,
    refuel_if_needed,
    sell_cargo,
)
from forktraders_tui.procedures.protocol import ProcedureContext

_ASTEROID_TYPES = {"ENGINEERED_ASTEROID", "ASTEROID", "ASTEROID_BASE"}


class AutoMiner:
    """Mines asteroids (using surveys if equipped), sells at nearest market & refuels."""

    name = "auto_miner"

    def __init__(self) -> None:
        self._state = "IDLE"
        self._surveys: list[dict[str, Any]] = []
        self._busy = False

    @property
    def state_label(self) -> str:
        return self._state

    async def on_start(self, ctx: ProcedureContext) -> None:
        ctx.log("auto_miner attached")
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
        ctx.log("auto_miner stopped")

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
            on_asteroid = (
                current_wp is not None
                and str(current_wp.get("type") or "") in _ASTEROID_TYPES
                and not is_stripped(current_wp)
            )
            if not on_asteroid:
                site = pick_best_asteroid(ctx.ship, ctx.waypoints, exclude_stripped=True)
                if site is None:
                    self._state = "NO_SITE"
                    ctx.log("No suitable asteroid found in system", level="WARNING")
                    return
                target = str(site["symbol"])
                self._state = f"NAV->{target}"
                await navigate_with_recovery(ctx, target)
                return

            if ctx.remaining_cooldown_seconds() > 0:
                self._state = "COOLDOWN"
                return

            await ensure_in_orbit(ctx)
            self._state = "MINING"
            if has_mount(ctx.ship, "MOUNT_SURVEYOR"):
                survey = pick_best_survey(
                    self._surveys,
                    str(current_wp["symbol"]),
                    now=ctx.now,
                )
                if survey is None:
                    res = await ctx.survey()
                    new_surveys = (res or {}).get("surveys") if isinstance(res, dict) else None
                    if isinstance(new_surveys, list):
                        self._surveys.extend(new_surveys)
                    return
                await ctx.extract_survey(survey)
            else:
                await ctx.extract()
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
