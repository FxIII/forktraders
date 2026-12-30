"""Declarative YAML Finite State Machine (`YamlFSM`) & `SpaceTradersFSM` base."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime
import inspect
import re
from typing import TYPE_CHECKING, Any, Callable

from box import Box

import yaml

from forktraders_tui.events import (
    AgentUpdated,
    ApiErrorEvent,
    ContractUpdated,
    CooldownReady,
    MarketUpdated,
    ShipArrived,
    ShipUpdated,
    ShipyardUpdated,
    TuiEvent,
)
from forktraders_tui.procedures.lib import (
    cargo_free,
    distance,
    ensure_docked,
    ensure_in_orbit,
    find_nearest_marketplace,
    is_stripped,
    is_survey_valid,
    navigate_with_recovery,
    pick_best_asteroid,
    refuel_if_needed,
    sell_cargo,
)

from forktraders_tui.procedures.protocol import SCOPE_KEYS

if TYPE_CHECKING:
    from forktraders_tui.procedures.protocol import ProcedureContext

_NAME_RE = re.compile(r"^((?:fleet:)?[^/\[:]+)(?:/([^/\[:]+))?(?:\[([^\]]+)\])?(?::(.+))?$")
_TRANSITION_ARROW_RE = re.compile(r"^(.+?)\s*->\s*(.+)$")
_ASTEROID_TYPES = {"ENGINEERED_ASTEROID", "ASTEROID", "ASTEROID_BASE"}

_AUTOWIRED_EVENT_MAP: tuple[tuple[type[Any], str], ...] = (
    (ShipArrived, "arrived"),
    (CooldownReady, "cooldown_ready"),
    (ShipUpdated, "ship_updated"),
    (MarketUpdated, "market_updated"),
    (ShipyardUpdated, "shipyard_updated"),
    (ContractUpdated, "contract_updated"),
    (AgentUpdated, "agent_updated"),
    (ApiErrorEvent, "api_error"),
)


@dataclass(frozen=True, slots=True)
class FsmUiSpec:
    """UI metadata for an event trigger exposed in `[5] AUTO`."""

    key: str
    label: str


@dataclass(frozen=True, slots=True)
class FsmTransition:
    """Single parsed transition rule from a `YamlFSM` docstring."""

    event: str
    from_states: tuple[str, ...]
    to: str | None
    pre: str | None = None
    guard: str | None = None
    post: str | None = None
    ui: FsmUiSpec | None = None


@dataclass(frozen=True, slots=True)
class FsmUiAction:
    """Active UI transition available in the current FSM state."""

    event: str
    key: str
    label: str
    to: str | None


@dataclass(frozen=True, slots=True)
class FsmHistoryEntry:
    """Recorded state transition for UI inspection."""

    timestamp: datetime
    from_state: str
    to_state: str
    event: str


class LocalEventEmitter:
    """Minimal async-friendly pub/sub emitter (`self.ev`) for `YamlFSM`."""

    def __init__(self) -> None:
        self._listeners: dict[str, list[Any]] = {}

    def on(self, event: str, callback: Any) -> None:
        self._listeners.setdefault(event, []).append(callback)

    def off(self, event: str, callback: Any) -> None:
        listeners = self._listeners.get(event)
        if listeners and callback in listeners:
            listeners.remove(callback)

    async def emit(self, event: str, *args: Any, **kwargs: Any) -> None:
        for cb in list(self._listeners.get(event, ())):
            res = cb(*args, **kwargs)
            if inspect.isawaitable(res):
                await res


async def _maybe_await(fn: Any, *args: Any, **kwargs: Any) -> Any:
    res = fn(*args, **kwargs)
    if inspect.isawaitable(res):
        return await res
    return res


def _resolve_di_call(
    fn: Any,
    scope_provider: Callable[[], dict[str, Any]],
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> tuple[tuple[Any, ...], dict[str, Any]]:
    """Inject live runtime scope values into `fn` parameters matching `SCOPE_KEYS`.

    Preserves full backwards compatibility with classic `(self)`, `(self, ev)`,
    `(self, *args, **kwargs)`, and positional-argument handlers.
    """
    sig = inspect.signature(fn)
    params = list(sig.parameters.values())
    if not params:
        return (), {}

    needs_di = any(
        p.name in SCOPE_KEYS
        and p.name not in kwargs
        and p.kind
        in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        )
        for p in params
    )
    if not needs_di:
        return args, kwargs

    scope = scope_provider()
    call_kwargs = dict(kwargs)
    remaining_args = list(args)
    call_args: list[Any] = []
    has_var_pos = any(p.kind is inspect.Parameter.VAR_POSITIONAL for p in params)
    has_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params)

    for p in params:
        if p.kind is inspect.Parameter.POSITIONAL_ONLY:
            if remaining_args:
                call_args.append(remaining_args.pop(0))
            elif p.name in scope:
                call_args.append(scope[p.name])
        elif p.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD:
            if has_var_pos:
                if p.name in call_kwargs:
                    call_args.append(call_kwargs.pop(p.name))
                elif p.name in scope:
                    call_args.append(scope[p.name])
                elif remaining_args:
                    call_args.append(remaining_args.pop(0))
                elif p.default is not inspect.Parameter.empty:
                    call_args.append(p.default)
            else:
                if p.name in call_kwargs:
                    continue
                if p.name in scope:
                    call_kwargs[p.name] = scope[p.name]
                elif remaining_args:
                    call_kwargs[p.name] = remaining_args.pop(0)
        elif p.kind is inspect.Parameter.KEYWORD_ONLY:
            if p.name not in call_kwargs and p.name in scope:
                call_kwargs[p.name] = scope[p.name]

    if has_var_pos and remaining_args:
        call_args.extend(remaining_args)
    if not has_var_kw:
        allowed_kw = {
            p.name
            for p in params
            if p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        }
        call_kwargs = {k: v for k, v in call_kwargs.items() if k in allowed_kw}

    return tuple(call_args), call_kwargs


def _parse_transition_name(raw: str) -> tuple[str, str | None, str | None, str | None]:
    match = _NAME_RE.match(raw.strip())
    if match is None:
        raise ValueError(f"Invalid FSM transition name: {raw!r}")
    event, pre, guard, post = match.groups()
    return (
        event.strip(),
        pre.strip() if pre else None,
        guard.strip() if guard else None,
        post.strip() if post else None,
    )


def _normalize_from(raw: Any) -> tuple[str, ...]:
    if raw is None:
        return ("*",)
    if isinstance(raw, (list, tuple, set)):
        items = tuple(str(x).strip() for x in raw if str(x).strip())
        return items or ("*",)
    text = str(raw).strip()
    if not text:
        return ("*",)
    if (text.startswith("(") and text.endswith(")")) or (
        text.startswith("[") and text.endswith("]")
    ):
        inner = text[1:-1]
        items = tuple(part.strip() for part in inner.split(",") if part.strip())
        return items or ("*",)
    if "," in text:
        items = tuple(part.strip() for part in text.split(",") if part.strip())
        return items or ("*",)
    return (text,)


def _parse_ui(raw: Any, event_name: str, attrs: dict[str, Any] | None = None) -> FsmUiSpec | None:
    if raw is True:
        return FsmUiSpec(key="", label=event_name.replace("_", " ").title())
    if isinstance(raw, dict):
        key = str(raw.get("key") or "").strip()
        label = str(raw.get("label") or event_name.replace("_", " ").title()).strip()
        return FsmUiSpec(key=key, label=label)
    if attrs and ("key" in attrs or "label" in attrs):
        key = str(attrs.get("key") or "").strip()
        label = str(attrs.get("label") or event_name.replace("_", " ").title()).strip()
        return FsmUiSpec(key=key, label=label)
    return None


def _split_compact_src(lhs: str) -> tuple[tuple[str, ...], str]:
    """Split optional `src - ev...` on the left side of `->`."""
    match = re.match(r"^(.+?)\s+-\s+(.+)$", lhs.strip())
    if match is None:
        return (("*",), lhs.strip())
    src_raw, ev_raw = match.groups()
    return (_normalize_from(src_raw), ev_raw.strip())


def _parse_compact_entry(spec_str: str, attrs: dict[str, Any] | None = None) -> FsmTransition:
    arrow_match = _TRANSITION_ARROW_RE.match(spec_str.strip())
    if arrow_match is None:
        raise ValueError(f"Invalid compact FSM transition (missing '->'): {spec_str!r}")
    lhs, rhs = arrow_match.groups()
    from_states, ev_expr = _split_compact_src(lhs)
    if attrs and "from" in attrs:
        from_states = _normalize_from(attrs["from"])
    to_raw = rhs.strip()
    to_state = None if to_raw in (".", "self", "") else to_raw
    event, pre, guard, post = _parse_transition_name(ev_expr)
    ui = _parse_ui(attrs.get("ui") if attrs else None, event, attrs)
    return FsmTransition(
        event=event,
        from_states=from_states,
        to=to_state,
        pre=pre,
        guard=guard,
        post=post,
        ui=ui,
    )


def _parse_transitions(descr: dict[str, Any]) -> list[FsmTransition]:
    parsed: list[FsmTransition] = []

    for item in descr.get("transitions") or []:
        if isinstance(item, str):
            parsed.append(_parse_compact_entry(item))
        elif isinstance(item, dict) and len(item) == 1:
            spec_str, attrs = next(iter(item.items()))
            if not isinstance(attrs, dict):
                raise ValueError(f"Transition attributes must be a mapping: {item!r}")
            parsed.append(_parse_compact_entry(str(spec_str), attrs))
        else:
            raise ValueError(f"Invalid transition entry: {item!r}")

    for raw in descr.get("events") or []:
        if not isinstance(raw, dict) or "name" not in raw:
            raise ValueError(f"Invalid FSM event entry: {raw!r}")
        event, pre, guard, post = _parse_transition_name(str(raw["name"]))
        from_states = _normalize_from(raw.get("from"))
        to_raw = raw.get("to")
        to_state = None if to_raw in (None, ".", "self") else str(to_raw).strip()
        ui = _parse_ui(raw.get("ui"), event, raw)
        parsed.append(
            FsmTransition(
                event=event,
                from_states=from_states,
                to=to_state,
                pre=pre,
                guard=guard,
                post=post,
                ui=ui,
            )
        )

    return parsed


class YamlFSM:
    """Base class for declarative YAML state-machine ship procedures.

    Supports both compact `transitions:` (`src - ev/pre[guard]:post -> dest`) and
    classic `pyfsm` `events:` mappings in the class docstring.
    """

    name: str = ""
    api: ProcedureContext

    def __init__(self) -> None:
        doc = inspect.getdoc(self.__class__) or ""
        if not doc.strip():
            raise ValueError(f"{self.__class__.__name__} requires a YAML docstring specification")
        descr = yaml.safe_load(doc)
        if not isinstance(descr, dict):
            raise ValueError(f"{self.__class__.__name__} docstring must parse to a YAML mapping")

        if not self.name:
            self.name = re.sub(r"(?<!^)(?=[A-Z])", "_", self.__class__.__name__).lower()

        self.initial: str = str(descr.get("initial") or "idle")
        self.current: str = self.initial
        self.ctx: Box = Box(default_box=True)
        self.ev: LocalEventEmitter = LocalEventEmitter()
        self.history: deque[FsmHistoryEntry] = deque(maxlen=50)
        self.last_error: str | None = None

        self._transitions: dict[tuple[str, str], list[FsmTransition]] = {}
        self._all_transitions: list[FsmTransition] = _parse_transitions(descr)
        self._declared_events: set[str] = set()
        self._states_order: list[str] = [self.initial]
        self._state_task: asyncio.Task[None] | None = None
        self._stopped: bool = False
        self._on_transition_cb: Any = None

        for trans in self._all_transitions:
            self._declared_events.add(trans.event)
            for src in trans.from_states:
                self._transitions.setdefault((src, trans.event), []).append(trans)
                if src != "*" and src not in self._states_order:
                    self._states_order.append(src)
            if trans.to and trans.to not in self._states_order:
                self._states_order.append(trans.to)

    @property
    def state_label(self) -> str:
        return self.current.upper()

    def declared_events(self) -> set[str]:
        """Return all event names declared in the YAML spec."""
        return set(self._declared_events)

    def all_states(self) -> list[str]:
        """Return ordered state names declared in the YAML spec."""
        return list(self._states_order)

    def ui_transitions(self) -> list[FsmUiAction]:
        """Return unique UI-triggerable transitions enabled for `self.current`."""
        actions: list[FsmUiAction] = []
        seen: set[str] = set()
        for trans in self._all_transitions:
            if trans.ui is None:
                continue
            if self.current not in trans.from_states and "*" not in trans.from_states:
                continue
            if (
                "*" in trans.from_states
                and self.current not in trans.from_states
                and trans.to == self.current
            ):
                continue
            if trans.event in seen:
                continue
            seen.add(trans.event)
            actions.append(
                FsmUiAction(
                    event=trans.event,
                    key=trans.ui.key,
                    label=trans.ui.label,
                    to=trans.to,
                )
            )
        return actions

    def context_snapshot(self) -> dict[str, Any]:
        """Return a shallow dict of `self.ctx` attributes for UI display."""
        if isinstance(self.ctx, Box):
            return self.ctx.to_dict()
        return dict(vars(self.ctx))

    # --- ShipProcedure lifecycle ---

    async def on_start(self, ctx: ProcedureContext) -> None:
        self.api = ctx
        shared_ctx = getattr(ctx, "ctx", None)
        if shared_ctx is not None:
            self.ctx = shared_ctx
        self._stopped = False
        self.last_error = None
        self.current = self.initial
        self.history.clear()
        attach_hook = getattr(self, "on_attach", None)
        if callable(attach_hook):
            await self._invoke(attach_hook)
        if "start" in self._declared_events:
            fired = await self.fire("start")
            if fired:
                return
        self._spawn_state(self.current)

    async def on_event(self, event: TuiEvent, ctx: ProcedureContext) -> None:
        self.api = ctx
        for event_type, name in _AUTOWIRED_EVENT_MAP:
            if isinstance(event, event_type) and name in self._declared_events:
                await self.fire(name, event)
                return

    async def on_stop(self, ctx: ProcedureContext) -> None:
        self.api = ctx
        self._stopped = True
        if "stop" in self._declared_events:
            await self.fire("stop")
        await self._cancel_state_task()

    # --- Core FSM engine ---

    def _resolve_handler(self, name: str | None) -> Any:
        if not name:
            return None
        fn = getattr(self, name, None)
        return fn if callable(fn) else None

    def _di_scope(self) -> dict[str, Any]:
        if hasattr(self, "api") and hasattr(self.api, "scope"):
            scope = self.api.scope()
            scope["proc"] = self
            return scope
        from forktraders_tui.procedures import lib as proc_lib

        return {"ctx": self.ctx, "proc": self, "lib": proc_lib}

    async def _invoke(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        call_args, call_kwargs = _resolve_di_call(fn, self._di_scope, args, kwargs)
        return await _maybe_await(fn, *call_args, **call_kwargs)

    async def _cancel_state_task(self) -> None:
        task = self._state_task
        self._state_task = None
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    def _spawn_state(self, state_name: str) -> None:
        if self._stopped:
            return
        handler = self._resolve_handler(state_name)
        if handler is None:
            return

        async def _run_state() -> None:
            try:
                result = await self._invoke(handler)
                if isinstance(result, str) and result and not self._stopped:
                    await self.fire(result)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = str(exc)
                if hasattr(self, "api"):
                    self.api.log(f"[{self.current}] {exc}", level="ERROR")
                if "error" in self._declared_events:
                    await self.fire("error", exc)

        self._state_task = asyncio.create_task(_run_state(), name=f"fsm-{self.name}-{state_name}")

    async def fire(self, event: str, *args: Any, **kwargs: Any) -> bool:
        """Attempt to trigger `event` from the current state."""
        candidates = [
            *self._transitions.get((self.current, event), ()),
            *self._transitions.get(("*", event), ()),
        ]
        if not candidates:
            return False

        for trans in candidates:
            pre_fn = self._resolve_handler(trans.pre)
            if pre_fn is not None:
                await self._invoke(pre_fn, *args, **kwargs)

            guard_fn = self._resolve_handler(trans.guard)
            allowed = True if guard_fn is None else bool(await self._invoke(guard_fn, *args, **kwargs))
            if not allowed:
                continue

            prev_state = self.current
            next_state = trans.to if trans.to is not None else prev_state
            reenter = trans.to is not None

            if reenter:
                if asyncio.current_task() is self._state_task:
                    self._state_task = None
                else:
                    await self._cancel_state_task()

            self.current = next_state
            self.history.append(
                FsmHistoryEntry(
                    timestamp=datetime.now(UTC),
                    from_state=prev_state,
                    to_state=next_state,
                    event=event,
                )
            )

            post_fn = self._resolve_handler(trans.post)
            if post_fn is not None:
                await self._invoke(post_fn, *args, **kwargs)

            await self.ev.emit("transition", prev_state, next_state, event)
            if callable(self._on_transition_cb):
                self._on_transition_cb()

            if reenter and not self._stopped:
                self._spawn_state(next_state)
            return True

        return False

    async def emit_fleet(self, signal: str, **payload: Any) -> None:
        """Broadcast a `fleet:<signal>` event to all active procedures via `ProcedureRunner`."""
        await self.api.emit(signal, **payload)

    # --- Standard built-in guards ---

    def its_me(self, event: Any = None, *_: Any, **__: Any) -> bool:
        ship_sym = (
            event.get("ship_symbol")
            if isinstance(event, dict)
            else getattr(event, "ship_symbol", None)
        )
        return bool(ship_sym and hasattr(self, "api") and ship_sym == self.api.ship_symbol)

    def here(self, event: Any = None, *_: Any, **__: Any) -> bool:
        wp_sym = (
            event.get("waypoint_symbol")
            if isinstance(event, dict)
            else getattr(event, "waypoint_symbol", None)
        )
        return bool(wp_sym and hasattr(self, "api") and wp_sym == self.api.waypoint_symbol)

    def same_system(self, event: Any = None, *_: Any, **__: Any) -> bool:
        sys_sym = (
            event.get("system_symbol")
            if isinstance(event, dict)
            else getattr(event, "system_symbol", None)
        )
        return bool(sys_sym and hasattr(self, "api") and sys_sym == self.api.system_symbol)

    def cargo_full(self, *_: Any, **__: Any) -> bool:
        return cargo_free(self.api.ship) <= 0

    def has_cargo(self, *_: Any, **__: Any) -> bool:
        return int(self.api.ship.get("cargo", {}).get("units") or 0) > 0

    def low_fuel(self, *_: Any, **__: Any) -> bool:
        fuel = self.api.ship.get("fuel", {})
        cap = int(fuel.get("capacity") or 0)
        cur = int(fuel.get("current") or 0)
        return cap > 0 and cur < max(1, int(cap * 0.35))

    def in_transit(self, *_: Any, **__: Any) -> bool:
        return str(self.api.ship.get("nav", {}).get("status") or "") == "IN_TRANSIT"

    def on_cooldown(self, *_: Any, **__: Any) -> bool:
        return self.api.remaining_cooldown_seconds() > 0


class SpaceTradersFSM(YamlFSM):
    """Generic SpaceTraders building-block states, guards, and hooks for `YamlFSM`."""

    def on_attach(self) -> None:
        defaults: dict[str, Any] = {
            "target": None,
            "leg": "site",
            "surveys": [],
            "visited": [],
            "cycles": 0,
            "scans": 0,
            "queue": [],
        }
        for key, value in defaults.items():
            if isinstance(self.ctx, Box):
                if key not in self.ctx:
                    self.ctx[key] = value
            elif not hasattr(self.ctx, key):
                setattr(self.ctx, key, value)
        self.api.log(f"{self.name} attached")

    @property
    def state_label(self) -> str:
        target = getattr(self.ctx, "target", None)
        if self.current == "navigating" and target:
            return f"NAV->{target}"
        return self.current.upper()

    # --- Generic guards ---

    def at_target(self, *_: Any, **__: Any) -> bool:
        target = getattr(self.ctx, "target", None)
        return bool(target and self.api.waypoint_symbol == target)

    def going_to_market(self, ev: Any = None, *_: Any, **__: Any) -> bool:
        if ev is not None and not self.its_me(ev):
            return False
        return getattr(self.ctx, "leg", None) == "market"

    def at_market(self, *_: Any, **__: Any) -> bool:
        m = find_nearest_marketplace(self.api.ship, self.api.wps)
        return m is not None and str(m.get("symbol") or "") == self.api.waypoint_symbol

    def on_asteroid(self, *_: Any, **__: Any) -> bool:
        wp = self.api.wp
        return (
            wp is not None
            and str(wp.get("type") or "") in _ASTEROID_TYPES
            and not is_stripped(wp)
        )

    def has_asteroid(self, *_: Any, **__: Any) -> bool:
        return pick_best_asteroid(self.api.ship, self.api.wps, exclude_stripped=True) is not None

    def on_gas_giant(self, *_: Any, **__: Any) -> bool:
        wp = self.api.wp
        return (
            wp is not None
            and str(wp.get("type") or "") == "GAS_GIANT"
            and not is_stripped(wp)
        )

    def has_gas_giant(self, *_: Any, **__: Any) -> bool:
        return any(w.get("type") == "GAS_GIANT" for w in self.api.wps)

    def has_scout_targets(self, *_: Any, **__: Any) -> bool:
        return len(self._scout_targets()) > 0

    def single_scout_target(self, *_: Any, **__: Any) -> bool:
        return len(self._scout_targets()) == 1

    def has_queued_tasks(self, *_: Any, **__: Any) -> bool:
        return bool(getattr(self.ctx, "queue", None))

    def claim_job(self, ev: Any = None, *_: Any, **__: Any) -> bool:
        if not isinstance(ev, dict):
            return False
        job_id = str(ev.get("job_id") or "")
        if not job_id:
            return False
        return self.api.claim_job(job_id)

    # --- Generic post/pre hooks ---

    def sync_transit(self, *_: Any, **__: Any) -> None:
        self.ctx.leg = "site"
        self.ctx.target = str(
            self.api.ship.get("nav", {}).get("route", {}).get("destination", {}).get("symbol")
            or self.api.waypoint_symbol
        )

    def set_market(self, *_: Any, **__: Any) -> None:
        m = find_nearest_marketplace(self.api.ship, self.api.wps)
        self.ctx.leg = "market"
        self.ctx.target = str(m["symbol"]) if m else None

    def set_current_site(self, *_: Any, **__: Any) -> None:
        self.ctx.leg = "site"
        self.ctx.target = self.api.waypoint_symbol

    def set_best_asteroid(self, *_: Any, **__: Any) -> None:
        site = pick_best_asteroid(self.api.ship, self.api.wps, exclude_stripped=True)
        self.ctx.leg = "site"
        self.ctx.target = str(site["symbol"]) if site else None

    def set_best_gas_giant(self, *_: Any, **__: Any) -> None:
        gas = [w for w in self.api.wps if w.get("type") == "GAS_GIANT"]
        origin = self.api.wp
        site = min(gas, key=lambda w: distance(origin, w)) if (gas and origin) else (gas[0] if gas else None)
        self.ctx.leg = "site"
        self.ctx.target = str(site["symbol"]) if site else None

    def set_next_scout(self, *_: Any, **__: Any) -> None:
        targets = self._scout_targets()
        if not targets:
            self.ctx.target = None
            return
        current = self.api.waypoint_symbol
        remaining = [w for w in targets if str(w.get("symbol") or "") not in self.ctx.visited]
        if not remaining:
            self.ctx.visited = [current] if any(w.get("symbol") == current for w in targets) else []
            remaining = [w for w in targets if str(w.get("symbol") or "") != current] or targets
        origin = self.api.current_waypoint
        next_wp = min(remaining, key=lambda w: distance(origin, w)) if origin else remaining[0]
        self.ctx.leg = "scout"
        self.ctx.target = str(next_wp["symbol"])

    def do_clear_surveys(self, *_: Any, **__: Any) -> None:
        self.ctx.surveys.clear()
        self.api.log("Surveys cleared")

    def reset_tour(self, *_: Any, **__: Any) -> None:
        self.ctx.visited = []
        self.ctx.target = None

    async def replan(self, *_: Any, **__: Any) -> None:
        await self.fire("start")

    async def enqueue_goto(self, *_: Any, **__: Any) -> None:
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
            "GOTO WAYPOINT",
            options,
            prompt="Select destination waypoint to append to queue:",
        )
        if wp_sym:
            self.ctx.queue.append({"op": "goto", "wp": wp_sym})
            self.api.log(f"Queued goto {wp_sym} (q={len(self.ctx.queue)})")

    async def enqueue_sell(self, *_: Any, **__: Any) -> None:
        inv = list(self.api.ship.get("cargo", {}).get("inventory", []))
        if not inv:
            self.api.log("Cargo is empty; nothing to sell")
            return
        options = [
            (
                str(item.get("symbol") or ""),
                f"{item.get('symbol')}  (x{item.get('units', 0)})",
            )
            for item in inv
            if item.get("symbol") and int(item.get("units") or 0) > 0
        ]
        if not options:
            self.api.log("Cargo is empty; nothing to sell")
            return
        symbol = await self.api.ask_choice(
            "SELL CARGO",
            options,
            prompt="Select good to sell (cancel amount modal to sell all):",
        )
        if not symbol:
            return
        available = next(
            (int(i.get("units") or 0) for i in inv if i.get("symbol") == symbol),
            0,
        )
        units = await self.api.ask_number(
            f"SELL {symbol}",
            prompt=f"Units to sell (1..{available}, Esc = ALL {available}):",
            min_amount=1,
            max_amount=available or 1,
        )
        task: dict[str, Any] = {"op": "sell", "symbol": symbol}
        if units is not None and units < available:
            task["units"] = units
        self.ctx.queue.append(task)
        qty_txt = str(task["units"]) if "units" in task else "ALL"
        self.api.log(f"Queued sell {symbol} ({qty_txt}) (q={len(self.ctx.queue)})")

    def enqueue_deliver(self, *_: Any, **__: Any) -> None:
        self.ctx.queue.append({"op": "deliver"})
        self.api.log(f"Queued deliver (q={len(self.ctx.queue)})")

    async def refuel_on_arrival(self, *_: Any, **__: Any) -> None:
        wp = self.api.current_waypoint
        if wp is not None and any(
            isinstance(t, dict) and str(t.get("symbol") or "") in {"MARKETPLACE", "FUEL_STATION"}
            for t in wp.get("traits", [])
        ):
            await refuel_if_needed(self.api, min_ratio=0.95)

    # --- Generic states ---

    async def ready(self) -> str:
        return "start"

    async def navigating(self) -> str | None:
        target = getattr(self.ctx, "target", None)
        if not target:
            return "no_target"
        if self.in_transit():
            return None
        if self.api.waypoint_symbol == target:
            return "arrived"
        await navigate_with_recovery(self.api, target)
        if not self.in_transit() and self.api.waypoint_symbol == target:
            return "arrived"
        return None

    async def harvesting(self) -> str:
        await ensure_in_orbit(self.api)
        wp = self.api.current_waypoint
        if wp is not None and str(wp.get("type") or "") == "GAS_GIANT":
            await self.api.siphon()
            self.ctx.cycles += 1
            return "done"

        harvesting_ctx = self.ctx.get("harvesting")
        survey = harvesting_ctx.get("survey") if isinstance(harvesting_ctx, dict) else None
        if isinstance(survey, dict) and survey:
            if not is_survey_valid(survey, self.api.waypoint_symbol, now=self.api.now):
                self._discard_survey(survey)
            else:
                res = await self.api.extract_survey(survey)
                if res is None:
                    self._discard_survey(survey)
                    return "done"
                self.ctx.cycles += 1
                return "done"

        await self.api.extract()
        self.ctx.cycles += 1
        return "done"

    def _discard_survey(self, survey: dict[str, Any]) -> None:
        self.ctx.harvesting.survey = None
        surveys_map = getattr(self.api, "surveys", None)
        if not isinstance(surveys_map, dict):
            return
        bucket = surveys_map.get(self.api.waypoint_symbol)
        if not isinstance(bucket, list):
            return
        sig = survey.get("signature")
        if sig:
            bucket[:] = [s for s in bucket if s.get("signature") != sig]
        else:
            bucket[:] = [s for s in bucket if s is not survey]

    async def selling(self) -> str:
        await sell_cargo(self.api)
        await refuel_if_needed(self.api)
        self.ctx.leg = "site"
        return "sold"

    async def scanning(self) -> str:
        current = self.api.waypoint_symbol
        targets = self._scout_targets()
        if any(w.get("symbol") == current for w in targets) and current not in self.ctx.visited:
            await self.api.refresh_waypoint(current)
            self.ctx.visited.append(current)
            self.ctx.scans += 1
            self.api.log(f"Updated intel at {current}")
        return "scanned"

    async def watching(self) -> str:
        await self.api.sleep(60.0)
        target = getattr(self.ctx, "target", None) or self.api.waypoint_symbol
        if target:
            await self.api.refresh_waypoint(target)
            self.ctx.scans += 1
            self.api.log(f"Refreshed intel at {target}")
        return "refresh"

    async def executing(self) -> str | None:
        queue: list[dict[str, Any]] = getattr(self.ctx, "queue", [])
        if not queue:
            return "empty"
        task = queue.pop(0)
        op = str(task.get("op") or "").lower()

        if op == "goto":
            wp_sym = str(task.get("wp") or "")
            if not wp_sym:
                return "step_done"
            self.ctx.target = wp_sym
            if self.api.waypoint_symbol == wp_sym:
                await self.refuel_on_arrival()
                return "step_done"
            # Refuel before departing if current waypoint supports it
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
                self.api.log(f"No {symbol} in cargo to sell")
                return "step_done"
            req_units = task["units"] if "units" in task else None
            qty = min(available, int(req_units)) if req_units is not None else available
            if qty > 0:
                await self.api.sell(symbol, qty)
                self.api.log(f"Sold {qty}x {symbol}")
            return "step_done"

        if op == "deliver":
            if not await ensure_docked(self.api):
                return "wait_arrival"
            await self._deliver_all_for_contracts()
            return "step_done"

        self.api.log(f"Unknown queued op: {op!r}", level="WARN")
        return "step_done"

    async def _deliver_all_for_contracts(self) -> None:
        inv_map = {
            str(item.get("symbol") or ""): int(item.get("units") or 0)
            for item in self.api.ship.get("cargo", {}).get("inventory", [])
            if item.get("symbol")
        }
        wp_sym = self.api.waypoint_symbol
        delivered_any = False
        for contract in self.api.contracts:
            if not contract.get("accepted") or contract.get("fulfilled"):
                continue
            contract_id = str(contract.get("id") or "")
            if not contract_id:
                continue
            terms = contract.get("terms") or {}
            for req in terms.get("deliver") or []:
                if not isinstance(req, dict):
                    continue
                if wp_sym and str(req.get("destinationSymbol") or "") != wp_sym:
                    continue
                symbol = str(req.get("tradeSymbol") or "")
                needed = int(req.get("unitsRequired") or 0) - int(req.get("unitsFulfilled") or 0)
                have = inv_map.get(symbol, 0)
                qty = min(needed, have)
                if qty > 0:
                    await self.api.deliver_contract(contract_id, symbol, qty)
                    inv_map[symbol] = have - qty
                    delivered_any = True
                    self.api.log(f"Delivered {qty}x {symbol} ({contract_id[:8]})")
        if not delivered_any:
            self.api.log("Nothing deliverable at current waypoint")

    def _scout_targets(self) -> list[dict[str, Any]]:
        scout_traits = {"MARKETPLACE", "SHIPYARD"}
        return [
            w
            for w in self.api.wps
            if any(
                isinstance(t, dict) and str(t.get("symbol") or "") in scout_traits
                for t in w.get("traits", [])
            )
        ]
