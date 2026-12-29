"""Full world-state resync helper for post-reset recovery from REPL or FSM."""

from __future__ import annotations

from typing import Any

_DETAIL_TRAITS = frozenset({"MARKETPLACE", "SHIPYARD"})


async def resync_all(
    store: Any,
    *,
    include_details: bool = True,
    clear_stale: bool = True,
) -> dict[str, int]:
    """Resync agent, ships, contracts, systems, waypoints, and market/shipyard details.

    Accepts either `StateStore` or `ProcedureContext` (`api`), so it works with
    `await lib.resync_all(store)`, `await lib.resync_all(api)`, and `await call(lib.resync_all)`.
    """
    target_store = getattr(store, "_store", store)

    if clear_stale:
        for attr in ("markets", "shipyards", "constructions"):
            container = getattr(target_store, attr, None)
            if isinstance(container, dict):
                container.clear()

    await target_store.refresh_all()

    wp_count = 0
    if include_details:
        waypoints_map = getattr(target_store, "waypoints", {}) or {}
        for sys_sym, wp_list in list(waypoints_map.items()):
            for wp in list(wp_list):
                wp_count += 1
                wp_sym = str(wp.get("symbol") or "")
                if not wp_sym:
                    continue
                traits = {
                    str(t.get("symbol") or "")
                    for t in wp.get("traits", [])
                    if isinstance(t, dict)
                }
                needs_details = (
                    bool(traits & _DETAIL_TRAITS)
                    or wp.get("type") == "JUMP_GATE"
                    or bool(wp.get("isUnderConstruction"))
                )
                if needs_details:
                    await target_store.refresh_waypoint_details(sys_sym, wp_sym)
    else:
        waypoints_map = getattr(target_store, "waypoints", {}) or {}
        wp_count = sum(len(v) for v in waypoints_map.values())

    return {
        "systems": len(getattr(target_store, "waypoints", {}) or {}),
        "waypoints": wp_count,
        "markets": len(getattr(target_store, "markets", {}) or {}),
        "shipyards": len(getattr(target_store, "shipyards", {}) or {}),
        "contracts": len(getattr(target_store, "contracts", []) or []),
    }
