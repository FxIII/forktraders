"""Autonomous probe scout procedure (editable user script)."""

from __future__ import annotations

from typing import Any

from forktraders_tui.events import ApiErrorEvent, ShipArrived, TuiEvent
from forktraders_tui.procedures.lib import distance, navigate_with_recovery
from forktraders_tui.procedures.protocol import ProcedureContext

_SCOUT_TRAITS = {"MARKETPLACE", "SHIPYARD"}


def _has_scout_trait(wp: dict[str, Any]) -> bool:
    return any(
        isinstance(t, dict) and str(t.get("symbol") or "") in _SCOUT_TRAITS
        for t in wp.get("traits", [])
    )


class ProbeScout:
    """Cycles through all MARKETPLACE/SHIPYARD waypoints in the system to refresh intel."""

    name = "probe_scout"

    def __init__(self) -> None:
        self._state = "INIT"
        self._visited: list[str] = []
        self._busy = False

    @property
    def state_label(self) -> str:
        return self._state

    async def on_start(self, ctx: ProcedureContext) -> None:
        ctx.log("probe_scout attached")
        await self._advance(ctx)

    async def on_event(self, event: TuiEvent, ctx: ProcedureContext) -> None:
        if isinstance(event, ApiErrorEvent):
            self._state = "ERROR"
            ctx.log(f"Halted on API error: {event.message}", level="ERROR")
            return
        if isinstance(event, ShipArrived):
            await self._advance(ctx)

    async def on_stop(self, ctx: ProcedureContext) -> None:
        self._state = "STOPPED"
        ctx.log("probe_scout stopped")

    async def _advance(self, ctx: ProcedureContext) -> None:
        if self._busy:
            return
        self._busy = True
        try:
            nav = ctx.ship.get("nav", {})
            if nav.get("status") == "IN_TRANSIT":
                self._state = "IN_TRANSIT"
                return

            current_sym = str(nav.get("waypointSymbol") or "")
            targets = [w for w in ctx.waypoints if _has_scout_trait(w)]
            if not targets:
                self._state = "NO_TARGETS"
                ctx.log("No MARKETPLACE or SHIPYARD waypoints in system", level="WARNING")
                return

            current_wp = next((w for w in targets if w.get("symbol") == current_sym), None)
            if current_wp is not None and current_sym not in self._visited:
                self._state = f"SCAN@{current_sym}"
                await ctx.refresh_waypoint(current_sym)
                self._visited.append(current_sym)
                ctx.log(f"Updated intel at {current_sym}")

            if len(targets) == 1:
                self._state = "WATCHING"
                ctx.schedule_after(60.0, self._periodic_refresh)
                return

            remaining = [w for w in targets if str(w.get("symbol") or "") not in self._visited]
            if not remaining:
                self._visited = [current_sym] if current_wp is not None else []
                remaining = [w for w in targets if str(w.get("symbol") or "") != current_sym]

            origin = next(
                (w for w in ctx.waypoints if w.get("symbol") == current_sym),
                current_wp,
            )
            next_wp = (
                min(remaining, key=lambda w: distance(origin, w))
                if origin is not None
                else remaining[0]
            )
            next_sym = str(next_wp["symbol"])
            self._state = f"NAV->{next_sym}"
            await navigate_with_recovery(ctx, next_sym)
        finally:
            self._busy = False

    async def _periodic_refresh(self, ctx: ProcedureContext) -> None:
        nav = ctx.ship.get("nav", {})
        current_sym = str(nav.get("waypointSymbol") or "")
        if current_sym:
            await ctx.refresh_waypoint(current_sym)
            ctx.log(f"Refreshed intel at {current_sym}")
        ctx.schedule_after(60.0, self._periodic_refresh)
