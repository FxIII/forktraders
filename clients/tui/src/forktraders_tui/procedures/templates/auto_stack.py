"""Sequential task queue FSM using `self.ctx.autostack` as its isolated namespace."""

from __future__ import annotations

from typing import Any

from forktraders_tui.procedures.fsm import SpaceTradersFSM
from forktraders_tui.procedures.lib import (
    distance,
    ensure_docked,
    navigate_with_recovery,
    refuel_if_needed,
)


class AutoStack(SpaceTradersFSM):
    """
    initial: idle
    transitions:
      - idle - start[in_transit]:sync_transit -> waiting
      - idle - start[has_autostack]         -> executing
      - idle - start                        -> idle

      - executing - step_done[has_autostack] -> executing
      - executing - step_done                -> idle
      - executing - empty                    -> idle
      - executing - wait_arrival             -> waiting

      - waiting - arrived[its_me]:refuel_on_arrival -> executing

      - (executing, waiting) - add_goto:stack_goto -> .:
          key: g
          label: Go To
      - (idle, paused) - add_goto/stack_goto[has_autostack] -> executing:
          key: g
          label: Go To

      - (executing, waiting) - add_sell:stack_sell -> .:
          key: s
          label: Sell
      - (idle, paused) - add_sell/stack_sell[has_autostack] -> executing:
          key: s
          label: Sell

      - (executing, waiting) - add_deliver:stack_deliver -> .:
          key: d
          label: Deliver
      - (idle, paused) - add_deliver/stack_deliver[has_autostack] -> executing:
          key: d
          label: Deliver

      - (executing, waiting) - add_switch:stack_switch -> .:
          key: x
          label: Switch
      - (idle, paused) - add_switch/stack_switch[has_autostack] -> executing:
          key: x
          label: Switch

      - pause -> paused:
          key: p
          label: Pause
      - (idle, paused, error) - resume[has_autostack] -> executing:
          key: r
          label: Resume
      - (paused, error) - resume -> idle:
          key: r
          label: Resume
    """

    name = "auto_stack"

    def _ns(self) -> dict[str, Any]:
        ns = getattr(self.ctx, "autostack", None)
        if not isinstance(ns, dict):
            ns = {"queue": [], "last_target": None, "procs": {}}
            self.ctx.autostack = ns
        ns.setdefault("queue", [])
        ns.setdefault("procs", {})
        return ns

    def register_proc(
        self,
        fn: Any,
        ref: int | None = None,
        *,
        append: bool = False,
    ) -> int:
        """Register a callable in `ctx.autostack.procs` under a 5-digit int `ref`."""
        import random

        procs = self._ns()["procs"]
        if ref is None:
            while True:
                candidate = random.randint(10000, 99999)
                if candidate not in procs and str(candidate) not in procs:
                    ref = candidate
                    break
        procs[ref] = fn
        if append:
            self._ns()["queue"].append({"op": "call", "ref": ref})
        return ref

    def on_attach(self) -> None:
        super().on_attach()
        self._ns()

    def has_autostack(self, *_: Any, **__: Any) -> bool:
        return bool(self._ns()["queue"])

    async def stack_goto(self, *_: Any, **__: Any) -> None:
        origin = self.api.wp
        options: list[tuple[str, str]] = []
        for wp in self.api.wps:
            sym = str(wp.get("symbol") or "")
            if not sym:
                continue
            wp_type = str(wp.get("type") or "")
            traits = {
                str(t.get("symbol") or "")
                for t in wp.get("traits", [])
                if isinstance(t, dict)
            }
            fuel_tag = " [FUEL]" if (traits & {"MARKETPLACE", "FUEL_STATION"}) else ""
            dist_txt = f"{distance(origin, wp):.0f}u" if origin else "?"
            options.append((sym, f"{sym} ({wp_type})  {dist_txt}{fuel_tag}"))
        options.sort(
            key=lambda item: distance(
                origin,
                next((w for w in self.api.wps if w.get("symbol") == item[0]), {}),
            )
            if origin
            else 0.0
        )
        wp_sym = await self.api.ask_choice(
            "AUTOSTACK // GOTO",
            options,
            prompt="Select destination waypoint to append:",
        )
        if wp_sym:
            ns = self._ns()
            ns["queue"].append({"op": "goto", "wp": wp_sym})
            self.api.log(f"[autostack] +goto {wp_sym} (q={len(ns['queue'])})")

    async def stack_sell(self, *_: Any, **__: Any) -> None:
        inv = list(self.api.ship.get("cargo", {}).get("inventory", []))
        options = [
            (
                str(item.get("symbol") or ""),
                f"{item.get('symbol')}  (x{item.get('units', 0)})",
            )
            for item in inv
            if item.get("symbol") and int(item.get("units") or 0) > 0
        ]
        if not options:
            self.api.log("[autostack] Cargo is empty")
            return
        symbol = await self.api.ask_choice(
            "AUTOSTACK // SELL",
            options,
            prompt="Select cargo to sell (Esc on amount = ALL):",
        )
        if not symbol:
            return
        available = next(
            (int(i.get("units") or 0) for i in inv if i.get("symbol") == symbol),
            0,
        )
        units = await self.api.ask_number(
            f"SELL {symbol}",
            prompt=f"Units (1..{available}, Esc = ALL {available}):",
            min_amount=1,
            max_amount=available or 1,
        )
        task: dict[str, Any] = {"op": "sell", "symbol": symbol}
        if units is not None and units < available:
            task["units"] = units
        ns = self._ns()
        ns["queue"].append(task)
        qty_txt = str(task["units"]) if "units" in task else "ALL"
        self.api.log(f"[autostack] +sell {symbol} ({qty_txt}) (q={len(ns['queue'])})")

    def stack_deliver(self, *_: Any, **__: Any) -> None:
        ns = self._ns()
        ns["queue"].append({"op": "deliver"})
        self.api.log(f"[autostack] +deliver (q={len(ns['queue'])})")

    async def stack_switch(self, *_: Any, **__: Any) -> None:
        from pathlib import Path

        from forktraders_tui.procedures.loader import (
            default_procedures_dir,
            discover_user_procedures,
        )

        seen: set[str] = set()
        options: list[tuple[str, str]] = []
        for path in discover_user_procedures(default_procedures_dir()):
            if path.stem not in seen:
                seen.add(path.stem)
                options.append((path.stem, f"{path.stem}  (user)"))
        tpl_dir = Path(__file__).resolve().parent
        if tpl_dir.is_dir():
            for path in sorted(tpl_dir.glob("*.py")):
                if path.name.startswith("_") or path.stem in seen:
                    continue
                seen.add(path.stem)
                options.append((path.stem, f"{path.stem}  (template)"))
        if not options:
            self.api.log("[autostack] No procedures available")
            return
        target = await self.api.ask_choice(
            "AUTOSTACK // SWITCH SCRIPT",
            options,
            prompt="Select procedure to switch to when reached:",
        )
        if target:
            ns = self._ns()
            ns["queue"].append({"op": "switch", "target": target})
            self.api.log(f"[autostack] +switch {target} (q={len(ns['queue'])})")

    async def executing(self) -> str | None:
        ns = self._ns()
        queue: list[dict[str, Any]] = ns["queue"]
        if not queue:
            return "empty"
        task = queue.pop(0)
        op = str(task.get("op") or "").lower()

        if op == "goto":
            wp_sym = str(task.get("wp") or "")
            if not wp_sym:
                return "step_done"
            ns["last_target"] = wp_sym
            self.ctx.target = wp_sym
            if self.api.waypoint_symbol == wp_sym:
                await self.refuel_on_arrival()
                return "step_done"
            await self.refuel_on_arrival()
            await navigate_with_recovery(self.api, wp_sym)
            if self.in_transit():
                return "wait_arrival"
            if self.api.waypoint_symbol == wp_sym:
                await self.refuel_on_arrival()
            return "step_done"

        if op == "sell":
            symbol = str(task.get("symbol") or "")
            if not symbol:
                return "step_done"
            if not await ensure_docked(self.api):
                return "wait_arrival"
            inv = list(self.api.ship.get("cargo", {}).get("inventory", []))
            available = next(
                (int(i.get("units") or 0) for i in inv if i.get("symbol") == symbol),
                0,
            )
            if available <= 0:
                self.api.log(f"[autostack] No {symbol} to sell")
                return "step_done"
            req_units = task["units"] if "units" in task else None
            qty = min(available, int(req_units)) if req_units is not None else available
            if qty > 0:
                await self.api.sell(symbol, qty)
                self.api.log(f"[autostack] Sold {qty}x {symbol}")
            return "step_done"

        if op == "deliver":
            if not await ensure_docked(self.api):
                return "wait_arrival"
            await self._deliver_all_for_contracts()
            return "step_done"

        if op == "switch":
            target = str(task.get("target") or "").strip()
            if not target:
                return "step_done"
            self.api.log(f"[autostack] Switching to {target}")
            await self.api.switch_to(target)
            return "empty"

        if op == "call":
            ref = task.get("ref")
            procs = ns.get("procs") or {}
            fn = procs.get(ref) if isinstance(procs, dict) else None
            if fn is None and isinstance(procs, dict) and ref is not None:
                fn = procs.get(str(ref))
            if not callable(fn):
                self.api.log(
                    f"[autostack] Missing or non-callable proc ref: {ref!r}",
                    level="WARN",
                )
                return "step_done"
            res = await self._invoke(fn)
            if isinstance(res, str) and res:
                return res
            if self.in_transit():
                return "wait_arrival"
            return "step_done"

        self.api.log(f"[autostack] Unknown op: {op!r}", level="WARN")
        return "step_done"

    async def refuel_on_arrival(self, *_: Any, **__: Any) -> None:
        wp = self.api.current_waypoint
        if wp is not None and any(
            isinstance(t, dict) and str(t.get("symbol") or "") in {"MARKETPLACE", "FUEL_STATION"}
            for t in wp.get("traits", [])
        ):
            await refuel_if_needed(self.api, min_ratio=0.95)
