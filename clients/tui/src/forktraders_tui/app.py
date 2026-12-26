"""ForkTradersTuiApp: Textual CRT Telemetry Deck application and entrypoint."""

from __future__ import annotations

import argparse
from collections.abc import Callable
import math
from typing import Any

from textual import events
from textual.app import App, ComposeResult, SystemCommand
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches
from textual.screen import Screen
from textual.widgets import Button, ContentSwitcher, DataTable, Footer, Input, Static, TextArea

from forktraders_tui.client import ApiError, SocketIOClient, SpaceTradersClient
from forktraders_tui.config import ProfileStore, TuiProfile, default_cache_path
from forktraders_tui.events import (
    AgentUpdated,
    ApiErrorEvent,
    ContractUpdated,
    CooldownReady,
    EventBus,
    LogMessage,
    MarketUpdated,
    ProcedureStateChanged,
    ShipArrived,
    ShipUpdated,
    ShipyardUpdated,
    SocketDeparture,
    TuiEvent,
)
from forktraders_tui.procedures.builtins import create_builtin_procedure
from forktraders_tui.procedures.fsm import YamlFSM
from forktraders_tui.procedures.fsm import YamlFSM
from forktraders_tui.procedures.loader import ProcedureLoadError, load_procedure_from_file
from forktraders_tui.procedures.protocol import ProcedureRunner
from forktraders_tui.store import StateStore
from forktraders_tui.ui.modals.amount_modal import AmountModal
from forktraders_tui.ui.modals.confirm_modal import ConfirmModal
from forktraders_tui.ui.modals.flight_mode_modal import FlightModeModal
from forktraders_tui.ui.modals.jump_warp_modal import JumpWarpModal
from forktraders_tui.ui.modals.login_modal import LoginModal
from forktraders_tui.ui.modals.procedure_modal import ProcedureModal
from forktraders_tui.ui.widgets.auto_view import AutoView
from forktraders_tui.ui.widgets.comms_log import CommsLog
from forktraders_tui.ui.widgets.contract_view import ContractView
from forktraders_tui.ui.widgets.fleet_roster import FleetRoster
from forktraders_tui.ui.widgets.header_bar import HeaderBar
from forktraders_tui.ui.widgets.market_view import MarketView
from forktraders_tui.ui.widgets.repl_view import ReplView
from forktraders_tui.ui.widgets.sector_radar import SectorRadar
from forktraders_tui.ui.widgets.ship_bridge import ShipBridge
from forktraders_tui.ui.widgets.shipyard_view import ShipyardView

_TAB_BUTTONS: tuple[tuple[str, str, str], ...] = (
    ("ops-view", "tab-ops", "[1] OPS & RADAR"),
    ("market-view", "tab-market", "[2] MARKET & CARGO"),
    ("contract-view", "tab-contracts", "[3] CONTRACTS"),
    ("shipyard-view", "tab-shipyard", "[4] SHIPYARD & FIT"),
    ("auto-view", "tab-auto", "[5] AUTO"),
    ("repl-view", "tab-repl", "[6] REPL"),
)

_TAB_IDS_BY_BUTTON: dict[str, str] = {btn_id: tab_id for tab_id, btn_id, _ in _TAB_BUTTONS}

_TAB_KEYS: dict[str, str] = {
    "1": "ops-view",
    "2": "market-view",
    "3": "contract-view",
    "4": "shipyard-view",
    "5": "auto-view",
    "6": "repl-view",
}

_HINT_LETTERS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"

_AUTO_SELECT_SINGLE_VERBS = frozenset(
    {"buy", "sell", "transfer", "transfer_ship", "jettison", "deliver", "supply", "fleet"}
)

_IDLE_BAR_HINTS: dict[str, str] = {
    "ops-view": "IDLE [OPS] | [n] Nav  [o] Orbit  [d] Dock  [e] Extract  [y] Survey  [m] Mode  [f] Fleet  [Space] Pag  [1-5] Tab",
    "market-view": "IDLE [MARKET] | [b] Buy  [s] Sell  [t] Transfer  [j] Jettison  [v/V] Mkt  [f] Fleet  [Space] Pag",
    "contract-view": "IDLE [CONTRACTS] | [g] Negotiate  [v] Accept  [l] Deliver  [h] Fulfill  [u] Supply  [f] Fleet  [Space] Pag",
    "shipyard-view": "IDLE [SHIPYARD] | [b] Buy  [h] Repair  [v] Quotes  [X] Scrap  [i] Install  [u] Remove  [f] Fleet",
    "auto-view": "IDLE [AUTO] | [a] Attach/Edit  [D] Detach  [f] Fleet  + active FSM keys  (Studio :8765)",
    "repl-view": "REPL | Esc: esci dall'input (poi [1-5] cambia tab)  Enter/i: scrivi  ↑↓: storia  Ctrl+L: pulisci",
}

_COMMS_EVENT_TYPES = (
    LogMessage,
    ApiErrorEvent,
    SocketDeparture,
    ShipArrived,
    CooldownReady,
    ProcedureStateChanged,
)

_REFRESH_EVENT_TYPES = (
    ShipUpdated,
    AgentUpdated,
    MarketUpdated,
    ShipyardUpdated,
    ContractUpdated,
    ShipArrived,
    CooldownReady,
    ProcedureStateChanged,
    SocketDeparture,
)


def _system_from_waypoint(waypoint_symbol: str | None) -> str:
    if not waypoint_symbol:
        return ""
    parts = waypoint_symbol.split("-")
    if len(parts) >= 2:
        return f"{parts[0]}-{parts[1]}"
    return ""


class ForkTradersTuiApp(App[None]):
    """Lo-fi sci-fi CRT telemetry & fleet control deck for SpaceTraders v2."""

    CSS_PATH = "ui/theme.tcss"
    TITLE = "FORKTRADERS // CRT-DECK"

    BINDINGS = [
        Binding("1", "switch_tab('ops-view')", "Ops"),
        Binding("2", "switch_tab('market-view')", "Market"),
        Binding("3", "switch_tab('contract-view')", "Contracts"),
        Binding("4", "switch_tab('shipyard-view')", "Shipyard"),
        Binding("5", "switch_tab('auto-view')", "Auto"),
        Binding("6", "switch_tab('repl-view')", "REPL"),
        Binding("ctrl+r", "refresh_all", "Refresh"),
        Binding("q", "quit", "Quit"),
        Binding("[", "cycle_ship(-1)", "Prev Ship", show=False),
        Binding("]", "cycle_ship(1)", "Next Ship", show=False),
        # Ship bridge hotkeys (guarded against Input focus and non-ops tab conflicts)
        Binding("o", "bridge_cmd('orbit')", "Orbit", show=False),
        Binding("d", "bridge_cmd('dock')", "Dock", show=False),
        Binding("n", "bridge_cmd('navigate')", "Navigate", show=False),
        Binding("m", "bridge_cmd('mode')", "Mode", show=False),
        Binding("e", "bridge_cmd('extract')", "Extract", show=False),
        Binding("y", "bridge_cmd('survey')", "Survey", show=False),
        Binding("p", "bridge_cmd('siphon')", "Siphon", show=False),
        Binding("r", "bridge_cmd('refuel')", "Refuel", show=False),
        Binding("c", "bridge_cmd('chart')", "Chart", show=False),
        Binding("x", "bridge_cmd('scan')", "Scan", show=False),
        Binding("w", "bridge_cmd('warp')", "Warp", show=False),
        Binding("z", "bridge_cmd('jump')", "Jump", show=False),
        Binding("a", "bridge_cmd('procedure')", "Procedure", show=False),
    ]

    def __init__(
        self,
        *,
        profile: TuiProfile | None = None,
        profile_store: ProfileStore | None = None,
        client: SpaceTradersClient | None = None,
        store: StateStore | None = None,
        event_bus: EventBus | None = None,
        procedure_runner: ProcedureRunner | None = None,
        socket_client: SocketIOClient | None = None,
        auto_connect_socket: bool = True,
    ) -> None:
        super().__init__()
        self.profile_store = profile_store or ProfileStore()
        self.profile = profile if profile is not None else self.profile_store.load()
        self.event_bus = event_bus or (store.event_bus if store is not None else EventBus())

        self._owns_client = client is None and store is None
        if client is not None:
            self.client = client
        elif store is not None:
            self.client = store.client
        else:
            self.client = SpaceTradersClient(self.profile.base_url, self.profile.token)

        self._auto_connect_socket = auto_connect_socket
        if socket_client is not None:
            self.socket_client: SocketIOClient | None = socket_client
        elif store is not None:
            self.socket_client = store.socket_client
        elif auto_connect_socket and self.profile.is_configured:
            self.socket_client = SocketIOClient(
                self.profile.base_url,
                self.profile.token,
                self.event_bus,
            )
        else:
            self.socket_client = None

        self.store = store or StateStore(
            self.client,
            self.event_bus,
            socket_client=self.socket_client,
            cache_path=default_cache_path(self.profile),
        )
        self.procedure_runner = procedure_runner or ProcedureRunner(self.store, self.event_bus)
        self.procedure_runner.set_prompt_handler(self._handle_procedure_prompt)

        self._active_tab: str = "ops-view"
        self._repair_quotes: dict[str, dict[str, Any]] = {}
        self._scrap_quotes: dict[str, dict[str, Any]] = {}
        self._unsubscribers: list[Callable[[], None]] = []
        self._refresh_scheduled: bool = False
        self._last_procedure_path: str = ""
        self._inspected_market_wp: str | None = None
        self._fsm_studio_server: Any = None
        self._fsm_studio_url: str | None = None

        # Key-chord state machine
        self._chord_state: str = "IDLE"
        self._chord_verb: str | None = None
        self._chord_label: str = ""
        self._chord_widget: Any | None = None
        self._chord_target: str | None = None
        self._chord_hints: dict[str, Any] = {}
        self._chord_prefix: str = ""
        self._chord_context: dict[str, Any] = {}
        self._command_bar_notice: str | None = None

    def compose(self) -> ComposeResult:
        yield HeaderBar(id="header-bar")
        with Horizontal(id="tab-bar"):
            for tab_id, btn_id, label in _TAB_BUTTONS:
                classes = "tab-btn -active" if tab_id == "ops-view" else "tab-btn"
                yield Button(label, id=btn_id, classes=classes)
        with Horizontal(id="main-split"):
            yield FleetRoster(id="fleet-roster")
            with ContentSwitcher(initial="ops-view", id="right-pane"):
                with Vertical(id="ops-view"):
                    yield ShipBridge(id="ship-bridge")
                    yield SectorRadar(id="sector-radar")
                yield MarketView(id="market-view")
                yield ContractView(id="contract-view")
                yield ShipyardView(id="shipyard-view")
                yield AutoView(id="auto-view")
                yield ReplView(id="repl-view", context_provider=self._build_repl_context)
        yield CommsLog(id="comms-log")
        yield Static(_IDLE_BAR_HINTS["ops-view"], id="command-bar", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        for btn in self.query("#tab-bar Button, #main-split Button"):
            btn.can_focus = False
        for log_view in self.query("#comms-log RichLog"):
            log_view.can_focus = False
        self._unsubscribers.append(self.event_bus.subscribe_all(self._on_bus_event))
        self.set_interval(1.0, self._on_tick)
        self._update_command_bar()
        self._start_fsm_studio(port=8765)

        if not self.profile.is_configured:
            self.push_screen(
                LoginModal(self.profile),
                callback=self._on_login_dismissed,
            )
        else:
            self.run_worker(self._bootstrap_session(), exclusive=True)

    async def on_unmount(self) -> None:
        for unsub in self._unsubscribers:
            unsub()
        self._unsubscribers.clear()

        await self.procedure_runner.shutdown()
        self.store.save_cache()

        if self._fsm_studio_server is not None:
            try:
                self._fsm_studio_server.shutdown()
                self._fsm_studio_server.server_close()
            except Exception:
                pass
            self._fsm_studio_server = None
            self._fsm_studio_url = None

        if self.socket_client is not None and self.socket_client.connected:
            try:
                await self.socket_client.disconnect()
            except Exception:
                pass

        if self._owns_client:
            try:
                await self.client.aclose()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Session lifecycle & tick
    # ------------------------------------------------------------------

    async def _bootstrap_session(self) -> None:
        if self._auto_connect_socket and self.socket_client is not None:
            try:
                await self.socket_client.connect()
            except Exception as exc:
                await self.event_bus.publish(
                    LogMessage(
                        message=f"Socket.IO offline ({exc}); continuing over HTTP",
                        level="WARN",
                        source="SIO",
                    )
                )

        await self.store.refresh_all()

        selected_ship = self._selected_ship()
        if selected_ship is not None:
            nav = selected_ship.get("nav", {})
            wp_sym = nav.get("waypointSymbol")
            sys_sym = nav.get("systemSymbol") or _system_from_waypoint(wp_sym)
            if isinstance(wp_sym, str) and wp_sym:
                if not self.store.selected_waypoint_symbol:
                    self.store.selected_waypoint_symbol = wp_sym
                if sys_sym:
                    await self.store.refresh_waypoint_details(sys_sym, wp_sym)

        self._refresh_all_views()

    def _on_login_dismissed(self, profile: TuiProfile | None) -> None:
        if profile is None or not profile.is_configured:
            self.run_worker(
                self.event_bus.publish(
                    LogMessage(
                        message="Login cancelled — no active profile configured.",
                        level="WARN",
                        source="AUTH",
                    )
                )
            )
            return

        self.profile = profile
        try:
            self.profile_store.save(profile)
        except OSError as exc:
            self.run_worker(
                self.event_bus.publish(
                    LogMessage(
                        message=f"Could not save profile: {exc}",
                        level="WARN",
                        source="AUTH",
                    )
                )
            )

        self.run_worker(self._apply_login_profile(profile), exclusive=True)

    def get_system_commands(self, screen: Screen[Any]) -> Any:
        yield from super().get_system_commands(screen)
        yield SystemCommand(
            "Add / Edit Profile (Login)",
            "Open authentication dialog to add or edit a server profile",
            self.action_open_login,
        )
        default_name, profiles = self.profile_store.list_profiles()
        for name, prof in profiles.items():
            marker = " [default]" if name == default_name else ""
            yield SystemCommand(
                f"Switch Profile: {name}{marker}",
                f"{prof.base_url} ({prof.agent_symbol or 'auto'})",
                lambda n=name: self._switch_to_profile(n),
            )

    def action_open_login(self) -> None:
        self.push_screen(
            LoginModal(self.profile),
            callback=self._on_login_dismissed,
        )

    def _switch_to_profile(self, name: str) -> None:
        switched = self.profile_store.switch(name)
        if switched is None:
            return
        self.profile = switched
        self.run_worker(self._apply_login_profile(switched), exclusive=True)

    async def _apply_login_profile(self, profile: TuiProfile) -> None:
        if self._owns_client:
            try:
                await self.client.aclose()
            except Exception:
                pass
            self.client = SpaceTradersClient(profile.base_url, profile.token)
            self.store.client = self.client
        else:
            self.client.set_token(profile.token)

        self.store.cache_path = default_cache_path(profile)
        self.store.waypoints.clear()
        self.store.markets.clear()
        self.store.shipyards.clear()
        self.store.constructions.clear()
        self.store._cache_loaded = False
        self._inspected_market_wp = None

        if self._auto_connect_socket:
            if self.socket_client is not None and self.socket_client.connected:
                try:
                    await self.socket_client.disconnect()
                except Exception:
                    pass
            self.socket_client = SocketIOClient(
                profile.base_url,
                profile.token,
                self.event_bus,
            )
            self.store.socket_client = self.socket_client

        await self.event_bus.publish(
            LogMessage(
                message=f"Authenticated against {profile.base_url}",
                level="INFO",
                source="AUTH",
            )
        )
        await self._bootstrap_session()

    async def _on_tick(self) -> None:
        if not self.is_mounted:
            return
        if not self.profile.is_configured and not self.store.ships:
            return
        await self.store.tick()
        self._refresh_live_timers()

    async def _on_bus_event(self, event: TuiEvent) -> None:
        if not self.is_mounted or not self.is_running:
            return
        if isinstance(event, _COMMS_EVENT_TYPES):
            base = self._base_screen()
            if base is not None:
                try:
                    base.query_one("#comms-log", CommsLog).append_event(event)
                except NoMatches:
                    pass
        if isinstance(event, _REFRESH_EVENT_TYPES):
            self._schedule_refresh()

    def _base_screen(self) -> Any | None:
        if not self.is_mounted or not self.screen_stack:
            return None
        base = self.screen_stack[0]
        return base if base.is_mounted else None

    def _schedule_refresh(self) -> None:
        if not self.is_mounted or not self.is_running or self._refresh_scheduled:
            return
        self._refresh_scheduled = True
        self.call_after_refresh(self._flush_scheduled_refresh)

    def _flush_scheduled_refresh(self) -> None:
        self._refresh_scheduled = False
        self._refresh_all_views()

    # ------------------------------------------------------------------
    # UI synchronization helpers
    # ------------------------------------------------------------------

    def _selected_ship(self) -> dict[str, Any] | None:
        sym = self.store.selected_ship_symbol
        if sym and sym in self.store.ships:
            return self.store.ships[sym]
        return None

    def _active_waypoint_symbol(self) -> str | None:
        ship = self._selected_ship()
        if ship is not None:
            wp = ship.get("nav", {}).get("waypointSymbol")
            if isinstance(wp, str) and wp:
                return wp
        return self.store.selected_waypoint_symbol

    def _refresh_live_timers(self) -> None:
        """Update only countdown-bearing widgets on 1s ticks without resetting tables."""
        base = self._base_screen()
        if base is None or not self.is_running:
            return
        sio_connected = bool(self.socket_client and self.socket_client.connected)
        try:
            base.query_one("#header-bar", HeaderBar).update_from_store(
                self.store,
                sio_connected=sio_connected,
            )
            base.query_one("#fleet-roster", FleetRoster).update_from_store(
                self.store,
                procedure_runner=self.procedure_runner,
            )
            base.query_one("#ship-bridge", ShipBridge).update_from_store(
                self.store,
                procedure_runner=self.procedure_runner,
            )
        except NoMatches:
            pass

    def _refresh_all_views(self) -> None:
        base = self._base_screen()
        if base is None or not self.is_running:
            return

        sio_connected = bool(self.socket_client and self.socket_client.connected)
        try:
            base.query_one("#header-bar", HeaderBar).update_from_store(
                self.store,
                sio_connected=sio_connected,
            )
            try:
                base.query_one("#fleet-roster", FleetRoster).update_from_store(
                    self.store,
                    procedure_runner=self.procedure_runner,
                )
            except NoMatches:
                self._schedule_refresh()
            if self._active_tab == "ops-view":
                base.query_one("#ship-bridge", ShipBridge).update_from_store(
                    self.store,
                    procedure_runner=self.procedure_runner,
                )
                base.query_one("#sector-radar", SectorRadar).update_from_store(self.store)

            ship = self._selected_ship()
            ship_sym = self.store.selected_ship_symbol
            wp_sym = self._active_waypoint_symbol()

            if self._active_tab == "market-view":
                market_wp = self._inspected_market_wp or wp_sym
                has_ship_here = bool(
                    market_wp
                    and any(
                        s.get("nav", {}).get("waypointSymbol") == market_wp
                        for s in self.store.ships.values()
                    )
                )
                dist_units = self._waypoint_distance(wp_sym, market_wp)
                market = self.store.markets.get(market_wp) if market_wp else None
                sys_sym = (
                    str(ship.get("nav", {}).get("systemSymbol") or "")
                    if ship
                    else _system_from_waypoint(market_wp or "")
                )
                base.query_one("#market-view", MarketView).update(
                    ship,
                    market,
                    waypoint_symbol=market_wp,
                    has_ship_present=has_ship_here,
                    distance_units=dist_units,
                    known_markets=self.store.markets,
                    system_waypoints=self.store.waypoints.get(sys_sym, []) if sys_sym else [],
                )
            elif self._active_tab == "contract-view":
                construction = self.store.constructions.get(wp_sym) if wp_sym else None
                base.query_one("#contract-view", ContractView).update(
                    self.store.contracts,
                    ship=ship,
                    construction=construction,
                    waypoint_symbol=wp_sym,
                )
            elif self._active_tab == "shipyard-view":
                shipyard = self.store.shipyards.get(wp_sym) if wp_sym else None
                repair_quote = self._repair_quotes.get(ship_sym) if ship_sym else None
                scrap_quote = self._scrap_quotes.get(ship_sym) if ship_sym else None
                base.query_one("#shipyard-view", ShipyardView).update(
                    ship,
                    shipyard,
                    waypoint_symbol=wp_sym,
                    repair_quote=repair_quote,
                    scrap_quote=scrap_quote,
                )
            elif self._active_tab == "auto-view":
                proc = self.procedure_runner.get_procedure(ship_sym) if ship_sym else None
                paused = self.procedure_runner.is_paused(ship_sym) if ship_sym else False
                logs = self.procedure_runner.get_logs(ship_sym) if ship_sym else []
                base.query_one("#auto-view", AutoView).update(
                    ship,
                    proc,
                    paused=paused,
                    logs=logs,
                )
            elif self._active_tab == "repl-view":
                base.query_one("#repl-view", ReplView).refresh_header()
        except NoMatches:
            return

    def _build_repl_context(self) -> dict[str, Any]:
        ship_sym = self.store.selected_ship_symbol or ""
        proc = self.procedure_runner.get_procedure(ship_sym) if ship_sym else None
        proc_api = getattr(proc, "api", None) if proc is not None else None
        if proc_api is not None and hasattr(proc_api, "scope"):
            ns = proc_api.scope()
            ns["proc"] = proc
            ns["runner"] = self.procedure_runner
            return ns

        from forktraders_tui.procedures import lib as proc_lib
        from forktraders_tui.query import QueryList

        return {
            "api": None,
            "client": self.client,
            "ctx": self.procedure_runner.ship_ctx(ship_sym) if ship_sym else None,
            "ship": None,
            "wp": None,
            "wps": QueryList([]),
            "waypoints": self.store.waypoints,
            "agent": self.store.agent,
            "ships": self.store.ships,
            "markets": self.store.markets,
            "shipyards": self.store.shipyards,
            "constructions": self.store.constructions,
            "contracts": self.store.contracts,
            "store": self.store,
            "bus": self.event_bus,
            "lib": proc_lib,
            "proc": proc,
            "runner": self.procedure_runner,
        }

    # ------------------------------------------------------------------
    # Navigation & keybinding actions
    # ------------------------------------------------------------------

    def action_switch_tab(self, tab_id: str) -> None:
        if isinstance(self.focused, (Input, TextArea)):
            return
        self._switch_tab(tab_id)

    def _switch_tab(self, tab_id: str) -> None:
        base = self._base_screen()
        if base is None:
            return
        if tab_id != "repl-view" and isinstance(self.focused, TextArea):
            self.set_focus(None)
        self._cancel_chord(update_bar=False)
        self._active_tab = tab_id
        base.query_one("#right-pane", ContentSwitcher).current = tab_id

        for tid, btn_id, _ in _TAB_BUTTONS:
            btn = base.query_one(f"#{btn_id}", Button)
            if tid == tab_id:
                btn.add_class("-active")
            else:
                btn.remove_class("-active")

        self._update_command_bar()
        self.call_after_refresh(self._refresh_all_views)
        if tab_id == "repl-view":
            try:
                repl = base.query_one("#repl-view", ReplView)
                repl.refresh_header()
                self.call_after_refresh(repl.focus_input)
            except NoMatches:
                pass

        wp_sym = self._active_waypoint_symbol()
        sys_sym = _system_from_waypoint(wp_sym)
        if (
            wp_sym
            and sys_sym
            and self.is_running
            and tab_id in {"market-view", "contract-view", "shipyard-view"}
        ):
            self.run_worker(self._refresh_waypoint_and_ui(sys_sym, wp_sym))

    def action_refresh_all(self) -> None:
        self.run_worker(self._refresh_everything(), exclusive=True)

    async def _refresh_everything(self) -> None:
        await self.store.refresh_all()
        wp_sym = self._active_waypoint_symbol()
        sys_sym = _system_from_waypoint(wp_sym)
        if wp_sym and sys_sym:
            await self.store.refresh_waypoint_details(sys_sym, wp_sym)
        self._refresh_all_views()

    async def _refresh_waypoint_and_ui(self, system_symbol: str, waypoint_symbol: str) -> None:
        if system_symbol and system_symbol not in self.store.waypoints:
            await self.store.refresh_system(system_symbol)
        await self.store.refresh_waypoint_details(system_symbol, waypoint_symbol)
        self._refresh_all_views()

    def action_cycle_ship(self, delta: int) -> None:
        if isinstance(self.focused, (Input, TextArea)):
            return
        symbols = list(self.store.ships.keys())
        if not symbols:
            return
        cur = self.store.selected_ship_symbol
        idx = symbols.index(cur) if cur in symbols else 0
        next_sym = symbols[(idx + delta) % len(symbols)]
        self.on_fleet_roster_ship_selected(FleetRoster.ShipSelected(next_sym))

    def action_bridge_cmd(self, command: str) -> None:
        if isinstance(self.focused, (Input, TextArea)):
            return
        if self._active_tab == "auto-view" and command != "procedure":
            return
        ship_sym = self.store.selected_ship_symbol
        if not ship_sym:
            return
        if command == "navigate" and self._active_tab != "ops-view":
            self.action_switch_tab("ops-view")
        self._handle_bridge_command(command, ship_sym, self.store.selected_waypoint_symbol)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if self._chord_state != "IDLE" or self._command_bar_notice is not None:
            self._cancel_chord()
        btn_id = event.button.id or ""
        if btn_id in _TAB_IDS_BY_BUTTON:
            event.stop()
            self._switch_tab(_TAB_IDS_BY_BUTTON[btn_id])

    # ------------------------------------------------------------------
    # Key-chord controller & command bar
    # ------------------------------------------------------------------

    def _clear_all_hints(self) -> None:
        base = self._base_screen()
        if base is None:
            return
        for selector, widget_cls in (
            ("#fleet-roster", FleetRoster),
            ("#sector-radar", SectorRadar),
            ("#market-view", MarketView),
            ("#contract-view", ContractView),
            ("#shipyard-view", ShipyardView),
            ("#auto-view", AutoView),
        ):
            try:
                base.query_one(selector, widget_cls).clear_hints()
            except NoMatches:
                pass

    def _cancel_chord(self, *, update_bar: bool = True, notice: str | None = None) -> None:
        self._chord_state = "IDLE"
        self._chord_verb = None
        self._chord_label = ""
        self._chord_widget = None
        self._chord_target = None
        self._chord_hints = {}
        self._chord_prefix = ""
        self._chord_context = {}
        self._command_bar_notice = notice
        self._clear_all_hints()
        if update_bar:
            self._update_command_bar()

    def _widget_page_info(self, widget: Any, target: str | None = None) -> tuple[int, int]:
        if isinstance(widget, FleetRoster):
            return (widget._page + 1, widget._total_pages())
        if isinstance(widget, SectorRadar):
            return (widget._page + 1, widget._total_pages())
        if isinstance(widget, MarketView):
            t = target or widget._active_hint_target or "market"
            page = widget._cargo_page + 1 if t == "cargo" else widget._market_page + 1
            return (page, widget._total_pages(t))
        if isinstance(widget, ContractView):
            t = target or widget._active_hint_target or "contracts"
            page = widget._construction_page + 1 if t == "construction" else widget._contracts_page + 1
            return (page, widget._total_pages(t))
        if isinstance(widget, ShipyardView):
            t = target or widget._active_hint_target or "catalog"
            if t == "modules":
                page = widget._modules_page + 1
            elif t == "mounts":
                page = widget._mounts_page + 1
            else:
                page = widget._catalog_page + 1
            return (page, widget._total_pages(t))
        return (1, 1)

    def _update_command_bar(self, *, page_info: tuple[int, int] | None = None) -> None:
        base = self._base_screen()
        if base is None:
            return
        try:
            bar = base.query_one("#command-bar", Static)
        except NoMatches:
            return

        bar.remove_class("-active")
        bar.remove_class("-danger")

        if self._chord_state == "CONFIRM_SCRAP":
            ship_sym = str(self._chord_context.get("ship_symbol") or "")
            bar.update(f"SCRAP {ship_sym}? [y/N]")
            bar.add_class("-danger")
            return

        if self._chord_state in ("CHOOSING_TARGET", "TRANSFER_TARGET_SHIP"):
            bar.add_class("-active")
            if self._chord_verb == "install":
                choices = " ".join(
                    f"{letter}:{item['symbol']}" for letter, item in self._chord_hints.items()
                )
                bar.update(f"CMD: [INSTALL] > {choices} | 1-4: Tab | Esc: annulla")
                return
            cur_page, total_pages = (
                page_info
                if page_info is not None
                else self._widget_page_info(self._chord_widget, self._chord_target)
            )
            prefix_part = f" {self._chord_prefix}_" if self._chord_prefix else ""
            bar.update(
                f"CMD: [{self._chord_label}] >{prefix_part} scegli target | "
                f"Space: pag {cur_page}/{total_pages} | 1-4: Tab | Esc: annulla"
            )
            return

        if self._command_bar_notice:
            bar.update(self._command_bar_notice)
            bar.add_class("-active")
            return

        bar.update(_IDLE_BAR_HINTS.get(self._active_tab, _IDLE_BAR_HINTS["ops-view"]))

    def _enter_target_chord(
        self,
        *,
        state: str = "CHOOSING_TARGET",
        verb: str,
        label: str,
        widget: Any | None,
        target: str | None,
        hints: dict[str, Any],
        context: dict[str, Any] | None = None,
    ) -> None:
        if not hints:
            self._cancel_chord(notice="Nessun target disponibile")
            return
        self._chord_state = state
        self._chord_verb = verb
        self._chord_label = label
        self._chord_widget = widget
        self._chord_target = target
        self._chord_hints = dict(hints)
        self._chord_prefix = ""
        self._chord_context = dict(context or {})
        self._command_bar_notice = None
        if len(hints) == 1 and verb in _AUTO_SELECT_SINGLE_VERBS:
            only_letter = next(iter(hints))
            self._resolve_chord_target(only_letter)
            return
        self._update_command_bar()

    def _advance_chord_page(self) -> None:
        widget = self._chord_widget
        if widget is None:
            return
        if isinstance(widget, (MarketView, ContractView, ShipyardView)):
            page_info = widget.next_page(self._chord_target)
        else:
            page_info = widget.next_page()
        self._update_command_bar(page_info=page_info)

    def _paginate_active_widget(self) -> None:
        base = self._base_screen()
        if base is None:
            return
        try:
            fleet = base.query_one("#fleet-roster", FleetRoster)
            if fleet.has_focus_within and fleet._total_pages() > 1:
                cur, total = fleet.next_page()
                self._command_bar_notice = f"FLEET ROSTER: pag {cur}/{total}"
                self._update_command_bar()
                return
        except NoMatches:
            pass

        if self._active_tab == "ops-view":
            cur, total = base.query_one("#sector-radar", SectorRadar).next_page()
            self._command_bar_notice = f"WAYPOINTS: pag {cur}/{total}"
        elif self._active_tab == "market-view":
            cur, total = base.query_one("#market-view", MarketView).next_page()
            self._command_bar_notice = f"MARKET: pag {cur}/{total}"
        elif self._active_tab == "contract-view":
            cur, total = base.query_one("#contract-view", ContractView).next_page()
            self._command_bar_notice = f"CONTRACTS: pag {cur}/{total}"
        elif self._active_tab == "shipyard-view":
            cur, total = base.query_one("#shipyard-view", ShipyardView).next_page()
            self._command_bar_notice = f"SHIPYARD: pag {cur}/{total}"
        self._update_command_bar()

    def on_key(self, event: events.Key) -> None:
        if len(self.screen_stack) > 1:
            return
        if isinstance(self.focused, (Input, TextArea)):
            return
        if event.key.startswith("ctrl+"):
            return

        key = event.key
        char = event.character or ""

        if self._chord_state == "CONFIRM_SCRAP":
            if key in _TAB_KEYS:
                self._cancel_chord(update_bar=False)
                self.action_switch_tab(_TAB_KEYS[key])
                event.prevent_default()
                event.stop()
                return
            if char in ("y", "Y") or key in ("y", "Y", "shift+y"):
                ship_sym = str(self._chord_context.get("ship_symbol") or "")
                self._cancel_chord()
                if ship_sym:
                    self.run_worker(self._execute_scrap_ship(ship_sym))
                event.prevent_default()
                event.stop()
                return
            if char in ("n", "N") or key in ("n", "N", "shift+n", "escape"):
                self._cancel_chord()
                event.prevent_default()
                event.stop()
                return
            event.prevent_default()
            event.stop()
            return

        if self._chord_state in ("CHOOSING_TARGET", "TRANSFER_TARGET_SHIP"):
            if key == "escape":
                self._cancel_chord()
                event.prevent_default()
                event.stop()
                return
            if key == "space":
                self._advance_chord_page()
                event.prevent_default()
                event.stop()
                return
            if key in _TAB_KEYS:
                self._cancel_chord(update_bar=False)
                self.action_switch_tab(_TAB_KEYS[key])
                event.prevent_default()
                event.stop()
                return
            target_letter = (
                char
                if (char and char in _HINT_LETTERS)
                else (key if key in _HINT_LETTERS else None)
            )
            if target_letter is not None:
                event.prevent_default()
                event.stop()
                candidate = self._chord_prefix + target_letter
                if candidate in self._chord_hints:
                    self._chord_prefix = ""
                    self._resolve_chord_target(candidate)
                elif any(k.startswith(candidate) and k != candidate for k in self._chord_hints):
                    self._chord_prefix = candidate
                    if isinstance(self._chord_widget, SectorRadar):
                        self._chord_widget.set_hint_prefix(candidate)
                    self._update_command_bar()
                elif self._chord_prefix:
                    self._chord_prefix = ""
                    if isinstance(self._chord_widget, SectorRadar):
                        self._chord_widget.set_hint_prefix("")
                    self._update_command_bar()
                return
            event.prevent_default()
            event.stop()
            return

        # --- IDLE state ---
        if self._command_bar_notice is not None:
            self._command_bar_notice = None
            self._update_command_bar()

        if key == "space":
            self._paginate_active_widget()
            event.prevent_default()
            event.stop()
            return

        if key == "f":
            self._start_fleet_chord()
            event.prevent_default()
            event.stop()
            return

        if key == "n":
            if self._active_tab != "ops-view":
                self.action_switch_tab("ops-view")
            self._start_navigate_chord()
            event.prevent_default()
            event.stop()
            return

        if self._active_tab == "ops-view":
            return

        if self._active_tab == "market-view":
            if key == "b":
                self._start_market_buy_chord()
            elif key == "s":
                self._start_market_sell_chord()
            elif key == "t":
                self._start_market_transfer_chord()
            elif key == "j":
                self._start_market_jettison_chord()
            elif key == "v":
                self._cycle_market_waypoint(1)
            elif key in ("V", "shift+v"):
                self._cycle_market_waypoint(-1)
            else:
                return
            event.prevent_default()
            event.stop()
            return

        if self._active_tab == "contract-view":
            base = self._base_screen()
            if base is None:
                return
            cv = base.query_one("#contract-view", ContractView)
            if key == "g":
                cv.action_negotiate()
            elif key == "v":
                cv.action_accept()
            elif key == "l":
                self._start_contract_deliver_chord()
            elif key == "h":
                cv.action_fulfill()
            elif key == "u":
                self._start_construction_supply_chord()
            else:
                return
            event.prevent_default()
            event.stop()
            return

        if self._active_tab == "shipyard-view":
            base = self._base_screen()
            if base is None:
                return
            sv = base.query_one("#shipyard-view", ShipyardView)
            if char == "X" or key in ("X", "shift+x"):
                self._start_scrap_confirm()
            elif key == "b":
                self._start_shipyard_buy_chord()
            elif key == "h":
                sv.action_repair()
            elif key == "v":
                self._fetch_shipyard_quotes()
            elif key == "i":
                self._start_shipyard_install_chord()
            elif key == "u":
                self._start_shipyard_remove_chord()
            else:
                return
            event.prevent_default()
            event.stop()
            return

        if self._active_tab == "auto-view":
            ship_sym = self.store.selected_ship_symbol or ""
            if char == "a" or key == "a":
                self.action_bridge_cmd("procedure")
                event.prevent_default()
                event.stop()
                return
            if char == "D" or key in ("D", "shift+d"):
                if ship_sym:
                    self.run_worker(self._detach_procedure_for_ship(ship_sym))
                event.prevent_default()
                event.stop()
                return
            if char == "E" or key in ("E", "shift+e"):
                self.action_bridge_cmd("procedure")
                event.prevent_default()
                event.stop()
                return
            proc = self.procedure_runner.get_procedure(ship_sym) if ship_sym else None
            if isinstance(proc, YamlFSM):
                pressed = char or key
                for action in proc.ui_transitions():
                    if action.key and pressed == action.key:
                        self.run_worker(self._trigger_auto_transition(ship_sym, action.event))
                        event.prevent_default()
                        event.stop()
                        return
            return

    # --- Chord starters ---

    def _start_fleet_chord(self) -> None:
        base = self._base_screen()
        if base is None:
            return
        fleet = base.query_one("#fleet-roster", FleetRoster)
        self._clear_all_hints()
        hints = fleet.set_hints()
        self._enter_target_chord(
            verb="fleet",
            label="FLEET",
            widget=fleet,
            target=None,
            hints=hints,
        )

    def _start_navigate_chord(self) -> None:
        base = self._base_screen()
        ship = self._selected_ship()
        if base is None or ship is None:
            self._cancel_chord(notice="Nessun target disponibile")
            return
        cur_wp = str(ship.get("nav", {}).get("waypointSymbol") or "")
        radar = base.query_one("#sector-radar", SectorRadar)
        self._clear_all_hints()
        hints = radar.set_hints(predicate=lambda wp: str(wp.get("symbol") or "") != cur_wp)
        self._enter_target_chord(
            verb="navigate",
            label="NAVIGATE",
            widget=radar,
            target=None,
            hints=hints,
            context={"ship_symbol": str(ship["symbol"])},
        )

    def _start_market_buy_chord(self) -> None:
        base = self._base_screen()
        ship = self._selected_ship()
        if base is None or ship is None:
            self._cancel_chord(notice="Nessun target disponibile")
            return
        mv = base.query_one("#market-view", MarketView)
        ship_status = ship.get("nav", {}).get("status")
        cargo = ship.get("cargo", {}) if isinstance(ship.get("cargo"), dict) else {}
        free = max(0, int(cargo.get("capacity") or 0) - int(cargo.get("units") or 0))
        if ship_status != "DOCKED" or not mv._live_market or free <= 0:
            self._cancel_chord(notice="Nessun target disponibile")
            return
        self._clear_all_hints()
        hints = mv.set_hints(
            "market",
            predicate=lambda g: isinstance(g.get("purchasePrice"), int) and g["purchasePrice"] > 0,
        )
        self._enter_target_chord(
            verb="buy",
            label="BUY",
            widget=mv,
            target="market",
            hints=hints,
            context={"ship_symbol": str(ship["symbol"])},
        )

    def _start_market_sell_chord(self) -> None:
        base = self._base_screen()
        ship = self._selected_ship()
        if base is None or ship is None:
            self._cancel_chord(notice="Nessun target disponibile")
            return
        mv = base.query_one("#market-view", MarketView)
        ship_status = ship.get("nav", {}).get("status")
        if ship_status != "DOCKED" or not mv._live_market:
            self._cancel_chord(notice="Nessun target disponibile")
            return
        wp_sym = self._active_waypoint_symbol()
        market = self.store.markets.get(wp_sym) if wp_sym else None
        trade_syms = {
            str(g.get("symbol") or "")
            for g in (market.get("tradeGoods", []) if isinstance(market, dict) else [])
            if isinstance(g, dict) and g.get("symbol")
        }
        self._clear_all_hints()
        hints = mv.set_hints(
            "cargo",
            predicate=lambda item: int(item.get("units") or 0) > 0
            and (not trade_syms or str(item.get("symbol") or "") in trade_syms),
        )
        self._enter_target_chord(
            verb="sell",
            label="SELL",
            widget=mv,
            target="cargo",
            hints=hints,
            context={"ship_symbol": str(ship["symbol"])},
        )

    def _start_market_transfer_chord(self) -> None:
        base = self._base_screen()
        ship = self._selected_ship()
        if base is None or ship is None:
            self._cancel_chord(notice="Nessun target disponibile")
            return
        ship_sym = str(ship["symbol"])
        src_wp = ship.get("nav", {}).get("waypointSymbol")
        has_peer = any(
            sym != ship_sym and s.get("nav", {}).get("waypointSymbol") == src_wp
            for sym, s in self.store.ships.items()
        )
        if not has_peer:
            self._cancel_chord(notice="Nessun target disponibile")
            return
        mv = base.query_one("#market-view", MarketView)
        self._clear_all_hints()
        hints = mv.set_hints("cargo", predicate=lambda item: int(item.get("units") or 0) > 0)
        self._enter_target_chord(
            verb="transfer",
            label="TRANSFER CARGO",
            widget=mv,
            target="cargo",
            hints=hints,
            context={"ship_symbol": ship_sym, "src_wp": src_wp},
        )

    def _start_market_jettison_chord(self) -> None:
        base = self._base_screen()
        ship = self._selected_ship()
        if base is None or ship is None:
            self._cancel_chord(notice="Nessun target disponibile")
            return
        mv = base.query_one("#market-view", MarketView)
        self._clear_all_hints()
        hints = mv.set_hints("cargo", predicate=lambda item: int(item.get("units") or 0) > 0)
        self._enter_target_chord(
            verb="jettison",
            label="JETTISON",
            widget=mv,
            target="cargo",
            hints=hints,
            context={"ship_symbol": str(ship["symbol"])},
        )

    def _can_fulfill_selected_contract(self) -> bool:
        base = self._base_screen()
        if base is None:
            return False
        cv = base.query_one("#contract-view", ContractView)
        contract = cv._selected_contract()
        return bool(
            contract
            and contract.get("accepted")
            and not contract.get("fulfilled")
            and cv._all_deliveries_fulfilled(contract)
        )

    def _start_contract_deliver_chord(self) -> None:
        base = self._base_screen()
        ship = self._selected_ship()
        if base is None or ship is None:
            self._cancel_chord(notice="Nessun target disponibile")
            return
        cv = base.query_one("#contract-view", ContractView)
        self._clear_all_hints()
        hints = cv.set_hints(
            "contracts",
            predicate=lambda c: bool(c.get("accepted"))
            and not bool(c.get("fulfilled"))
            and cv._next_unfulfilled_delivery(c) is not None,
        )
        self._enter_target_chord(
            verb="deliver",
            label="DELIVER",
            widget=cv,
            target="contracts",
            hints=hints,
            context={"ship_symbol": str(ship["symbol"])},
        )

    def _start_construction_supply_chord(self) -> None:
        base = self._base_screen()
        ship = self._selected_ship()
        if base is None or ship is None:
            self._cancel_chord(notice="Nessun target disponibile")
            return
        cv = base.query_one("#contract-view", ContractView)
        if not cv._construction or cv._construction.get("isComplete"):
            self._cancel_chord(notice="Nessun target disponibile")
            return
        self._clear_all_hints()
        hints = cv.set_hints(
            "construction",
            predicate=lambda m: int(m.get("fulfilled") or 0) < int(m.get("required") or 0),
        )
        self._enter_target_chord(
            verb="supply",
            label="SUPPLY",
            widget=cv,
            target="construction",
            hints=hints,
            context={"ship_symbol": str(ship["symbol"])},
        )

    def _start_shipyard_buy_chord(self) -> None:
        base = self._base_screen()
        if base is None:
            return
        sv = base.query_one("#shipyard-view", ShipyardView)
        if not sv._live_shipyard:
            self._cancel_chord(notice="Nessun target disponibile")
            return
        self._clear_all_hints()
        hints = sv.set_hints("catalog")
        self._enter_target_chord(
            verb="buy_ship",
            label="BUY SHIP",
            widget=sv,
            target="catalog",
            hints=hints,
        )

    def _fetch_shipyard_quotes(self) -> None:
        ship = self._selected_ship()
        if ship is None or ship.get("nav", {}).get("status") != "DOCKED":
            self._cancel_chord(notice="Nessun target disponibile")
            return
        ship_sym = str(ship["symbol"])
        self.run_worker(self._fetch_repair_quote(ship_sym))
        self.run_worker(self._fetch_scrap_quote(ship_sym))

    def _start_scrap_confirm(self) -> None:
        ship = self._selected_ship()
        if ship is None or ship.get("nav", {}).get("status") != "DOCKED":
            self._cancel_chord(notice="Nessun target disponibile")
            return
        ship_sym = str(ship["symbol"])
        self._cancel_chord()

        def _on_scrap_confirm(confirmed: bool | None) -> None:
            if confirmed:
                self.run_worker(self._execute_scrap_ship(ship_sym))

        self.push_screen(
            ConfirmModal(
                title=f"SCRAP SHIP // {ship_sym}",
                prompt=f"Permanently scrap {ship_sym}? This action cannot be undone.",
                confirm_label="SCRAP \\[y]",
                cancel_label="CANCEL \\[n]",
            ),
            callback=_on_scrap_confirm,
        )

    def _start_shipyard_install_chord(self) -> None:
        ship = self._selected_ship()
        if ship is None or ship.get("nav", {}).get("status") != "DOCKED":
            self._cancel_chord(notice="Nessun target disponibile")
            return
        inventory = ship.get("cargo", {}).get("inventory", [])
        installables: list[dict[str, str]] = []
        if isinstance(inventory, list):
            for item in inventory:
                if not isinstance(item, dict):
                    continue
                sym = str(item.get("symbol") or "")
                units = int(item.get("units") or 0)
                if units <= 0:
                    continue
                if sym.startswith("MODULE_"):
                    installables.append({"symbol": sym, "kind": "module"})
                elif sym.startswith("MOUNT_"):
                    installables.append({"symbol": sym, "kind": "mount"})
        hints = {
            _HINT_LETTERS[i]: entry
            for i, entry in enumerate(installables[: len(_HINT_LETTERS)])
        }
        self._clear_all_hints()
        self._enter_target_chord(
            verb="install",
            label="INSTALL",
            widget=None,
            target=None,
            hints=hints,
            context={"ship_symbol": str(ship["symbol"])},
        )

    def _start_shipyard_remove_chord(self) -> None:
        base = self._base_screen()
        ship = self._selected_ship()
        if base is None or ship is None or ship.get("nav", {}).get("status") != "DOCKED":
            self._cancel_chord(notice="Nessun target disponibile")
            return
        sv = base.query_one("#shipyard-view", ShipyardView)
        mounts_focused = sv.query_one("#mounts-table", DataTable).has_focus
        if mounts_focused and sv._mounts:
            target = "mounts"
        elif sv._modules:
            target = "modules"
        elif sv._mounts:
            target = "mounts"
        else:
            self._cancel_chord(notice="Nessun target disponibile")
            return
        self._clear_all_hints()
        hints = sv.set_hints(target)
        self._enter_target_chord(
            verb="remove",
            label=f"REMOVE {target.upper()}",
            widget=sv,
            target=target,
            hints=hints,
            context={"ship_symbol": str(ship["symbol"]), "kind": target},
        )

    # --- Chord resolution ---

    def _resolve_chord_target(self, letter: str) -> None:
        state = self._chord_state
        verb = self._chord_verb
        target_payload = self._chord_hints.get(letter)
        ctx = dict(self._chord_context)

        if target_payload is None:
            return

        if state == "TRANSFER_TARGET_SHIP":
            target_ship = str(target_payload)
            src_ship = str(ctx.get("ship_symbol") or "")
            trade_sym = str(ctx.get("trade_symbol") or "")
            max_units = int(ctx.get("max_units") or 1)
            self._cancel_chord()

            def _on_transfer_amount(units: int | None) -> None:
                if units is not None:
                    self.run_worker(
                        self._execute_transfer(src_ship, trade_sym, units, target_ship)
                    )

            self.push_screen(
                AmountModal(
                    title=f"TRANSFER {trade_sym}",
                    prompt=f"Transfer {trade_sym} from {src_ship} to {target_ship}",
                    max_amount=max_units,
                    confirm_label="TRANSFER",
                ),
                callback=_on_transfer_amount,
            )
            return

        if verb == "fleet":
            ship_sym = str(target_payload)
            self._cancel_chord()
            self.on_fleet_roster_ship_selected(FleetRoster.ShipSelected(ship_sym))
            return

        if verb == "navigate":
            dest = str(target_payload)
            ship_sym = str(ctx.get("ship_symbol") or self.store.selected_ship_symbol or "")
            self._cancel_chord()
            if ship_sym and dest:
                self.store.selected_waypoint_symbol = dest
                self._handle_bridge_command("navigate", ship_sym, dest)
            return

        if verb == "buy":
            good = target_payload
            ship_sym = str(ctx.get("ship_symbol") or "")
            ship = self.store.ships.get(ship_sym)
            self._cancel_chord()
            if not ship or not isinstance(good, dict):
                return
            cargo = ship.get("cargo", {}) if isinstance(ship.get("cargo"), dict) else {}
            free = max(0, int(cargo.get("capacity") or 0) - int(cargo.get("units") or 0))
            trade_vol = good.get("tradeVolume")
            max_units: int | None = free if free > 0 else None
            if isinstance(trade_vol, int) and trade_vol > 0 and max_units is not None:
                max_units = min(max_units, trade_vol)
            self.on_market_view_buy_requested(
                MarketView.BuyRequested(
                    ship_symbol=ship_sym,
                    trade_symbol=str(good["symbol"]),
                    max_units=max_units,
                )
            )
            return

        if verb == "sell":
            item = target_payload
            ship_sym = str(ctx.get("ship_symbol") or "")
            self._cancel_chord()
            if not isinstance(item, dict):
                return
            units = int(item.get("units") or 0)
            if units > 0:
                self.on_market_view_sell_requested(
                    MarketView.SellRequested(
                        ship_symbol=ship_sym,
                        trade_symbol=str(item["symbol"]),
                        max_units=units,
                    )
                )
            return

        if verb == "transfer":
            item = target_payload
            ship_sym = str(ctx.get("ship_symbol") or "")
            src_wp = ctx.get("src_wp")
            if not isinstance(item, dict):
                self._cancel_chord()
                return
            trade_sym = str(item.get("symbol") or "")
            units = int(item.get("units") or 0)
            base = self._base_screen()
            if base is None or units <= 0:
                self._cancel_chord(notice="Nessun target disponibile")
                return
            self._clear_all_hints()
            fleet = base.query_one("#fleet-roster", FleetRoster)
            ship_hints = fleet.set_hints(
                predicate=lambda s: str(s.get("symbol") or "") != ship_sym
                and s.get("nav", {}).get("waypointSymbol") == src_wp
            )
            self._enter_target_chord(
                state="TRANSFER_TARGET_SHIP",
                verb="transfer_ship",
                label=f"TRANSFER {trade_sym} -> SHIP",
                widget=fleet,
                target=None,
                hints=ship_hints,
                context={
                    "ship_symbol": ship_sym,
                    "trade_symbol": trade_sym,
                    "max_units": units,
                },
            )
            return

        if verb == "jettison":
            item = target_payload
            ship_sym = str(ctx.get("ship_symbol") or "")
            self._cancel_chord()
            if not isinstance(item, dict):
                return
            units = int(item.get("units") or 0)
            if units > 0:
                self.on_market_view_jettison_requested(
                    MarketView.JettisonRequested(
                        ship_symbol=ship_sym,
                        trade_symbol=str(item["symbol"]),
                        max_units=units,
                    )
                )
            return

        if verb == "deliver":
            contract = target_payload
            ship_sym = str(ctx.get("ship_symbol") or "")
            base = self._base_screen()
            self._cancel_chord()
            if base is None or not isinstance(contract, dict):
                return
            cv = base.query_one("#contract-view", ContractView)
            delivery = cv._next_unfulfilled_delivery(contract)
            if not delivery:
                return
            trade_sym = str(delivery.get("tradeSymbol") or "")
            remaining = max(
                1,
                int(delivery.get("unitsRequired") or 0)
                - int(delivery.get("unitsFulfilled") or 0),
            )
            cargo_units = cv._ship_cargo_units(trade_sym)
            max_units = min(remaining, cargo_units) if cargo_units > 0 else remaining
            self.on_contract_view_deliver_contract_requested(
                ContractView.DeliverContractRequested(
                    contract_id=str(contract["id"]),
                    ship_symbol=ship_sym,
                    trade_symbol=trade_sym,
                    max_units=max_units,
                )
            )
            return

        if verb == "supply":
            mat = target_payload
            ship_sym = str(ctx.get("ship_symbol") or "")
            base = self._base_screen()
            self._cancel_chord()
            if base is None or not isinstance(mat, dict):
                return
            cv = base.query_one("#contract-view", ContractView)
            trade_sym = str(mat.get("tradeSymbol") or "")
            remaining = max(0, int(mat.get("required") or 0) - int(mat.get("fulfilled") or 0))
            if remaining <= 0:
                return
            wp_sym = (
                str(cv._construction.get("symbol") or "")
                if isinstance(cv._construction, dict)
                else ""
            ) or self._active_waypoint_symbol() or ""
            sys_sym = _system_from_waypoint(wp_sym)
            cargo_units = cv._ship_cargo_units(trade_sym)
            max_units = min(remaining, cargo_units) if cargo_units > 0 else remaining
            self.on_contract_view_supply_construction_requested(
                ContractView.SupplyConstructionRequested(
                    system_symbol=sys_sym,
                    waypoint_symbol=wp_sym,
                    ship_symbol=ship_sym,
                    trade_symbol=trade_sym,
                    max_units=max_units,
                )
            )
            return

        if verb == "buy_ship":
            entry = target_payload
            self._cancel_chord()
            if not isinstance(entry, dict):
                return
            wp_sym = self._active_waypoint_symbol() or ""
            ship_type = str(entry.get("type") or "")
            price = entry.get("purchasePrice")
            if ship_type and wp_sym:
                self.on_shipyard_view_buy_ship_requested(
                    ShipyardView.BuyShipRequested(
                        ship_type=ship_type,
                        waypoint_symbol=wp_sym,
                        price=int(price) if isinstance(price, int) else None,
                    )
                )
            return

        if verb == "install":
            entry = target_payload
            ship_sym = str(ctx.get("ship_symbol") or "")
            self._cancel_chord()
            if not isinstance(entry, dict) or not ship_sym:
                return
            sym = str(entry.get("symbol") or "")
            if entry.get("kind") == "module":
                self.run_worker(self._execute_install_module(ship_sym, sym))
            elif entry.get("kind") == "mount":
                self.run_worker(self._execute_install_mount(ship_sym, sym))
            return

        if verb == "remove":
            entry = target_payload
            ship_sym = str(ctx.get("ship_symbol") or "")
            kind = str(ctx.get("kind") or "")
            self._cancel_chord()
            if not isinstance(entry, dict) or not ship_sym:
                return
            sym = str(entry.get("symbol") or "")
            if kind == "modules" and sym:
                self.run_worker(self._execute_remove_module(ship_sym, sym))
            elif kind == "mounts" and sym:
                self.run_worker(self._execute_remove_mount(ship_sym, sym))
            return

    # ------------------------------------------------------------------
    # FleetRoster & SectorRadar messages
    # ------------------------------------------------------------------

    def _waypoint_distance(self, origin_sym: str | None, target_sym: str | None) -> int | None:
        if not origin_sym or not target_sym or origin_sym == target_sym:
            return None
        sys_sym = _system_from_waypoint(origin_sym) or _system_from_waypoint(target_sym)
        if not sys_sym:
            return None
        waypoints = self.store.waypoints.get(sys_sym, [])
        by_sym = {str(w.get("symbol") or ""): w for w in waypoints if w.get("symbol")}
        a = by_sym.get(origin_sym)
        b = by_sym.get(target_sym)
        if a is None or b is None:
            return None
        return round(math.hypot(float(b.get("x", 0)) - float(a.get("x", 0)), float(b.get("y", 0)) - float(a.get("y", 0))))

    def _cycle_market_waypoint(self, delta: int) -> None:
        ship = self._selected_ship()
        ship_wp = str(ship.get("nav", {}).get("waypointSymbol") or "") if ship else ""
        sys_sym = (
            str(ship.get("nav", {}).get("systemSymbol") or "")
            if ship
            else _system_from_waypoint(self._active_waypoint_symbol() or "")
        )
        if not sys_sym:
            return
        waypoints = self.store.waypoints.get(sys_sym, [])
        markets = [
            w
            for w in waypoints
            if any(
                isinstance(t, dict) and t.get("symbol") == "MARKETPLACE"
                for t in w.get("traits", [])
            )
            and w.get("symbol")
        ]
        by_sym = {str(w.get("symbol") or ""): w for w in waypoints if w.get("symbol")}
        origin = by_sym.get(ship_wp)
        if origin is not None:
            markets.sort(
                key=lambda w: math.hypot(
                    float(w.get("x", 0)) - float(origin.get("x", 0)),
                    float(w.get("y", 0)) - float(origin.get("y", 0)),
                )
            )
        ordered = [str(w["symbol"]) for w in markets]
        if ship_wp and ship_wp not in ordered:
            ordered.insert(0, ship_wp)
        if not ordered:
            return
        current = self._inspected_market_wp or ship_wp or ordered[0]
        idx = ordered.index(current) if current in ordered else 0
        next_wp = ordered[(idx + delta) % len(ordered)]
        self._inspected_market_wp = None if next_wp == ship_wp else next_wp
        if next_wp not in self.store.markets and self.is_running:
            self.run_worker(
                self._refresh_waypoint_and_ui(sys_sym, next_wp),
                exclusive=True,
                group="wp-details",
            )
        self._refresh_all_views()

    def on_fleet_roster_ship_selected(self, message: FleetRoster.ShipSelected) -> None:
        self._inspected_market_wp = None
        self.store.selected_ship_symbol = message.ship_symbol
        ship = self.store.ships.get(message.ship_symbol)
        if ship is not None:
            nav = ship.get("nav", {})
            ship_sys = nav.get("systemSymbol") or ""
            ship_wp = nav.get("waypointSymbol") or ""
            if ship_wp:
                self.store.selected_waypoint_symbol = ship_wp
            if ship_sys and ship_wp and self.is_running:
                self.run_worker(
                    self._refresh_waypoint_and_ui(ship_sys, ship_wp),
                    exclusive=True,
                    group="wp-details",
                )
        self._refresh_all_views()

    def on_sector_radar_waypoint_selected(self, message: SectorRadar.WaypointSelected) -> None:
        self.store.selected_waypoint_symbol = message.waypoint_symbol
        sys_sym = _system_from_waypoint(message.waypoint_symbol)
        if (
            sys_sym
            and self.is_running
            and self._active_tab in ("market-view", "contract-view", "shipyard-view")
        ):
            self.run_worker(
                self._refresh_waypoint_and_ui(sys_sym, message.waypoint_symbol),
                exclusive=True,
                group="wp-details",
            )
        self._refresh_all_views()

    # ------------------------------------------------------------------
    # ShipBridge command dispatch
    # ------------------------------------------------------------------

    def on_ship_bridge_command_requested(self, message: ShipBridge.CommandRequested) -> None:
        self._handle_bridge_command(
            message.command,
            message.ship_symbol,
            message.target_waypoint,
        )

    def _handle_bridge_command(
        self,
        command: str,
        ship_symbol: str,
        target_waypoint: str | None = None,
    ) -> None:
        ship = self.store.ships.get(ship_symbol)
        if ship is None:
            return

        if command == "procedure":
            proc_name, state_label, is_active = self.procedure_runner.status_for(ship_symbol)
            self.push_screen(
                ProcedureModal(
                    ship_symbol,
                    active_procedure_name=proc_name,
                    state_label=state_label,
                    is_active=is_active,
                    is_paused=self.procedure_runner.is_paused(ship_symbol),
                    initial_path=self._last_procedure_path,
                ),
                callback=self._on_procedure_modal_dismissed,
            )
            return

        if command == "mode":
            current_mode = str(ship.get("nav", {}).get("flightMode", "CRUISE"))

            def _on_mode(mode: str | None) -> None:
                if mode:
                    self.run_worker(self._run_manual_ship_cmd(ship_symbol, "patch_nav", mode))

            self.push_screen(
                FlightModeModal(current_mode=current_mode, ship_symbol=ship_symbol),
                callback=_on_mode,
            )
            return

        if command in {"warp", "jump"}:
            nav = ship.get("nav", {})
            cur_wp = str(nav.get("waypointSymbol", ""))
            sys_sym = str(nav.get("systemSymbol", ""))
            candidates = self.store.waypoints.get(sys_sym, [])

            def _on_dest(dest: str | None) -> None:
                if dest:
                    self.run_worker(self._run_manual_ship_cmd(ship_symbol, command, dest))

            self.push_screen(
                JumpWarpModal(
                    mode=command.upper(),
                    ship_symbol=ship_symbol,
                    current_waypoint=cur_wp,
                    candidates=candidates,
                ),
                callback=_on_dest,
            )
            return

        if command == "navigate":
            dest = target_waypoint or self.store.selected_waypoint_symbol
            cur_wp = ship.get("nav", {}).get("waypointSymbol")
            if not dest or dest == cur_wp:
                self.run_worker(
                    self.event_bus.publish(
                        LogMessage(
                            message=f"{ship_symbol}: select a different destination waypoint first.",
                            level="WARN",
                            source="NAV",
                        )
                    )
                )
                return
            self.run_worker(self._run_manual_ship_cmd(ship_symbol, "navigate", dest))
            return

        self.run_worker(self._run_manual_ship_cmd(ship_symbol, command))

    async def _run_manual_ship_cmd(
        self,
        ship_symbol: str,
        command: str,
        *args: Any,
    ) -> None:
        await self.procedure_runner.pause_for_manual(ship_symbol)

        if command == "orbit":
            await self.store.orbit(ship_symbol)
        elif command == "dock":
            await self.store.dock(ship_symbol)
        elif command == "navigate":
            await self.store.navigate(ship_symbol, str(args[0]))
        elif command == "patch_nav":
            await self.store.patch_nav(ship_symbol, str(args[0]))
        elif command == "extract":
            await self.store.extract(ship_symbol)
        elif command == "survey":
            await self.store.survey(ship_symbol)
        elif command == "siphon":
            await self.store.siphon(ship_symbol)
        elif command == "refuel":
            await self.store.refuel(ship_symbol)
        elif command == "chart":
            await self.store.chart(ship_symbol)
        elif command == "scan":
            await self.store.scan_waypoints(ship_symbol)
        elif command == "warp":
            await self.store.warp(ship_symbol, str(args[0]))
        elif command == "jump":
            await self.store.jump(ship_symbol, str(args[0]))

        self._refresh_all_views()

    # ------------------------------------------------------------------
    # ProcedureModal callback
    # ------------------------------------------------------------------

    def _on_procedure_modal_dismissed(self, result: dict[str, Any] | None) -> None:
        if not isinstance(result, dict):
            return
        self.run_worker(self._apply_procedure_action(result))

    async def _apply_procedure_action(self, result: dict[str, Any]) -> None:
        action = result.get("action")
        ship_symbol = str(result.get("ship_symbol") or "")
        if not ship_symbol:
            return

        if action == "attach":
            builtin_name = str(result.get("builtin") or "").strip()
            path = str(result.get("path") or "").strip()
            try:
                if builtin_name:
                    procedure = create_builtin_procedure(builtin_name)
                else:
                    procedure = load_procedure_from_file(path)
                    self._last_procedure_path = path
            except (ProcedureLoadError, Exception) as exc:
                target_label = builtin_name or path
                await self.event_bus.publish(
                    LogMessage(
                        message=f"Failed to load procedure '{target_label}': {exc}",
                        level="ERROR",
                        source="PROC",
                    )
                )
                return
            await self.procedure_runner.attach(ship_symbol, procedure)
        elif action == "detach":
            await self.procedure_runner.detach(ship_symbol)
        elif action == "pause":
            await self.procedure_runner.pause_for_manual(ship_symbol)
        elif action == "resume":
            await self.procedure_runner.resume(ship_symbol)

        self._refresh_all_views()

    # ------------------------------------------------------------------
    # AutoView messages
    # ------------------------------------------------------------------

    def on_auto_view_trigger_transition(self, message: AutoView.TriggerTransition) -> None:
        ship_sym = self.store.selected_ship_symbol
        if ship_sym:
            self.run_worker(self._trigger_auto_transition(ship_sym, message.event_name))

    def on_auto_view_attach_requested(self, _: AutoView.AttachRequested) -> None:
        self.action_bridge_cmd("procedure")

    def on_auto_view_edit_requested(self, _: AutoView.EditRequested) -> None:
        self.action_bridge_cmd("procedure")

    def on_auto_view_studio_requested(self, _: AutoView.StudioRequested) -> None:
        self.open_fsm_studio()

    async def _handle_procedure_prompt(self, kind: str, spec: dict[str, Any]) -> Any:
        """Show a Textual modal for `ProcedureContext.ask_choice` / `ask_number`."""
        import asyncio

        loop = asyncio.get_running_loop()
        future: asyncio.Future[Any] = loop.create_future()

        def _done(value: Any) -> None:
            if not future.done():
                future.set_result(value)

        if kind == "choice":
            from forktraders_tui.ui.modals.choice_modal import ChoiceModal

            self.push_screen(
                ChoiceModal(
                    title=str(spec.get("title") or "SELECT"),
                    options=list(spec.get("options") or []),
                    prompt=str(spec.get("prompt") or ""),
                ),
                callback=_done,
            )
            return await future

        if kind == "number":
            self.push_screen(
                AmountModal(
                    title=str(spec.get("title") or "AMOUNT"),
                    prompt=str(spec.get("prompt") or ""),
                    min_amount=int(spec.get("min_amount") or 1),
                    max_amount=spec.get("max_amount"),
                    confirm_label="OK",
                ),
                callback=_done,
            )
            return await future

        return None

    def on_auto_view_detach_requested(self, _: AutoView.DetachRequested) -> None:
        ship_sym = self.store.selected_ship_symbol
        if ship_sym:
            self.run_worker(self._detach_procedure_for_ship(ship_sym))

    def _start_fsm_studio(self, *, port: int = 8765) -> str | None:
        """Start the embedded local FSM Studio HTTP server on `127.0.0.1:<port>`."""
        import threading

        from forktraders_tui.fsm_studio.server import create_server
        from forktraders_tui.procedures.loader import seed_default_procedures

        if self._fsm_studio_server is not None:
            return self._fsm_studio_url
        try:
            seed_default_procedures()
            server = create_server(host="127.0.0.1", port=port)
            thread = threading.Thread(
                target=server.serve_forever,
                name="forktraders-fsm-studio",
                daemon=True,
            )
            thread.start()
            self._fsm_studio_server = server
            actual_port = server.server_address[1]
            self._fsm_studio_url = f"http://127.0.0.1:{actual_port}"
            self.store.append_log(f"FSM Studio listening on {self._fsm_studio_url}")
            return self._fsm_studio_url
        except OSError as exc:
            self.store.append_log(f"FSM Studio port {port} unavailable: {exc}")
            return None

    def open_fsm_studio(self, *, open_browser: bool = True) -> str | None:
        """Ensure FSM Studio is running on port 8765 and optionally open the browser."""
        import webbrowser

        from forktraders_tui.procedures.loader import default_procedures_dir

        url = self._start_fsm_studio(port=8765)
        if not url:
            return None
        ship_sym = self.store.selected_ship_symbol
        if ship_sym:
            proc = self.procedure_runner.get_procedure(ship_sym)
            proc_name = getattr(proc, "name", "") if proc is not None else ""
            if proc_name:
                candidate = default_procedures_dir() / f"{proc_name}.py"
                if candidate.is_file():
                    url = f"{url}?proc=user/{candidate.name}"

        if open_browser and url:
            webbrowser.open(url)
        self.notify(f"FSM Studio: {url}", title="AUTO")
        return url

    async def _trigger_auto_transition(self, ship_symbol: str, event_name: str) -> None:
        await self.procedure_runner.fire_ui_event(ship_symbol, event_name)
        self._refresh_all_views()

    async def _detach_procedure_for_ship(self, ship_symbol: str) -> None:
        await self.procedure_runner.detach(ship_symbol)
        self._refresh_all_views()

    # ------------------------------------------------------------------
    # MarketView messages
    # ------------------------------------------------------------------

    def on_market_view_buy_requested(self, message: MarketView.BuyRequested) -> None:
        def _on_amount(units: int | None) -> None:
            if units is not None:
                self.run_worker(
                    self._execute_market_buy(message.ship_symbol, message.trade_symbol, units)
                )

        self.push_screen(
            AmountModal(
                title=f"BUY {message.trade_symbol}",
                prompt=f"Purchase {message.trade_symbol} with {message.ship_symbol}",
                max_amount=message.max_units,
                confirm_label="BUY",
            ),
            callback=_on_amount,
        )

    async def _execute_market_buy(self, ship_symbol: str, trade_symbol: str, units: int) -> None:
        await self.procedure_runner.pause_for_manual(ship_symbol)
        await self.store.purchase(ship_symbol, trade_symbol, units)
        self._refresh_all_views()

    def on_market_view_sell_requested(self, message: MarketView.SellRequested) -> None:
        def _on_amount(units: int | None) -> None:
            if units is not None:
                self.run_worker(
                    self._execute_market_sell(message.ship_symbol, message.trade_symbol, units)
                )

        self.push_screen(
            AmountModal(
                title=f"SELL {message.trade_symbol}",
                prompt=f"Sell {message.trade_symbol} from {message.ship_symbol}",
                max_amount=message.max_units,
                default_amount=message.max_units,
                confirm_label="SELL",
            ),
            callback=_on_amount,
        )

    async def _execute_market_sell(self, ship_symbol: str, trade_symbol: str, units: int) -> None:
        await self.procedure_runner.pause_for_manual(ship_symbol)
        await self.store.sell(ship_symbol, trade_symbol, units)
        self._refresh_all_views()

    def on_market_view_jettison_requested(self, message: MarketView.JettisonRequested) -> None:
        def _on_amount(units: int | None) -> None:
            if units is not None:
                self.run_worker(
                    self._execute_jettison(message.ship_symbol, message.trade_symbol, units)
                )

        self.push_screen(
            AmountModal(
                title=f"JETTISON {message.trade_symbol}",
                prompt=f"Jettison {message.trade_symbol} from {message.ship_symbol}",
                max_amount=message.max_units,
                confirm_label="JETTISON",
            ),
            callback=_on_amount,
        )

    async def _execute_jettison(self, ship_symbol: str, trade_symbol: str, units: int) -> None:
        await self.procedure_runner.pause_for_manual(ship_symbol)
        await self.store.jettison(ship_symbol, trade_symbol, units)
        self._refresh_all_views()

    def on_market_view_transfer_requested(self, message: MarketView.TransferRequested) -> None:
        source = self.store.ships.get(message.ship_symbol)
        if source is None:
            return
        src_wp = source.get("nav", {}).get("waypointSymbol")
        target_ship = next(
            (
                sym
                for sym, s in self.store.ships.items()
                if sym != message.ship_symbol and s.get("nav", {}).get("waypointSymbol") == src_wp
            ),
            None,
        )
        if not target_ship:
            self.run_worker(
                self.event_bus.publish(
                    LogMessage(
                        message=f"No other ship at {src_wp} to receive transfer.",
                        level="WARN",
                        source="CARGO",
                    )
                )
            )
            return

        def _on_amount(units: int | None) -> None:
            if units is not None:
                self.run_worker(
                    self._execute_transfer(
                        message.ship_symbol,
                        message.trade_symbol,
                        units,
                        target_ship,
                    )
                )

        self.push_screen(
            AmountModal(
                title=f"TRANSFER {message.trade_symbol}",
                prompt=f"Transfer {message.trade_symbol} from {message.ship_symbol} to {target_ship}",
                max_amount=message.max_units,
                confirm_label="TRANSFER",
            ),
            callback=_on_amount,
        )

    async def _execute_transfer(
        self,
        ship_symbol: str,
        trade_symbol: str,
        units: int,
        target_ship_symbol: str,
    ) -> None:
        await self.procedure_runner.pause_for_manual(ship_symbol)
        await self.store.transfer(ship_symbol, trade_symbol, units, target_ship_symbol)
        self._refresh_all_views()

    def on_market_view_refuel_requested(self, message: MarketView.RefuelRequested) -> None:
        self.run_worker(self._run_manual_ship_cmd(message.ship_symbol, "refuel"))

    # ------------------------------------------------------------------
    # ContractView messages
    # ------------------------------------------------------------------

    def on_contract_view_negotiate_contract_requested(
        self,
        message: ContractView.NegotiateContractRequested,
    ) -> None:
        self.run_worker(self._execute_negotiate(message.ship_symbol))

    async def _execute_negotiate(self, ship_symbol: str) -> None:
        await self.procedure_runner.pause_for_manual(ship_symbol)
        await self.store.negotiate_contract(ship_symbol)
        self._refresh_all_views()

    def on_contract_view_accept_contract_requested(
        self,
        message: ContractView.AcceptContractRequested,
    ) -> None:
        self.run_worker(self._execute_accept(message.contract_id))

    async def _execute_accept(self, contract_id: str) -> None:
        await self.store.accept_contract(contract_id)
        self._refresh_all_views()

    def on_contract_view_deliver_contract_requested(
        self,
        message: ContractView.DeliverContractRequested,
    ) -> None:
        def _on_amount(units: int | None) -> None:
            if units is not None:
                self.run_worker(
                    self._execute_deliver(
                        message.contract_id,
                        message.ship_symbol,
                        message.trade_symbol,
                        units,
                    )
                )

        self.push_screen(
            AmountModal(
                title=f"DELIVER {message.trade_symbol}",
                prompt=f"Deliver {message.trade_symbol} from {message.ship_symbol} to contract {message.contract_id}",
                max_amount=message.max_units,
                default_amount=message.max_units,
                confirm_label="DELIVER",
            ),
            callback=_on_amount,
        )

    async def _execute_deliver(
        self,
        contract_id: str,
        ship_symbol: str,
        trade_symbol: str,
        units: int,
    ) -> None:
        await self.procedure_runner.pause_for_manual(ship_symbol)
        await self.store.deliver_contract(contract_id, ship_symbol, trade_symbol, units)
        self._refresh_all_views()

    def on_contract_view_fulfill_contract_requested(
        self,
        message: ContractView.FulfillContractRequested,
    ) -> None:
        self.run_worker(self._execute_fulfill(message.contract_id))

    async def _execute_fulfill(self, contract_id: str) -> None:
        await self.store.fulfill_contract(contract_id)
        self._refresh_all_views()

    def on_contract_view_supply_construction_requested(
        self,
        message: ContractView.SupplyConstructionRequested,
    ) -> None:
        def _on_amount(units: int | None) -> None:
            if units is not None:
                self.run_worker(
                    self._execute_supply_construction(
                        message.system_symbol,
                        message.waypoint_symbol,
                        message.ship_symbol,
                        message.trade_symbol,
                        units,
                    )
                )

        self.push_screen(
            AmountModal(
                title=f"SUPPLY {message.trade_symbol}",
                prompt=f"Supply {message.trade_symbol} to {message.waypoint_symbol}",
                max_amount=message.max_units,
                default_amount=message.max_units,
                confirm_label="SUPPLY",
            ),
            callback=_on_amount,
        )

    async def _execute_supply_construction(
        self,
        system_symbol: str,
        waypoint_symbol: str,
        ship_symbol: str,
        trade_symbol: str,
        units: int,
    ) -> None:
        await self.procedure_runner.pause_for_manual(ship_symbol)
        await self.store.supply_construction(
            system_symbol,
            waypoint_symbol,
            ship_symbol,
            trade_symbol,
            units,
        )
        self._refresh_all_views()

    # ------------------------------------------------------------------
    # ShipyardView messages
    # ------------------------------------------------------------------

    def on_shipyard_view_buy_ship_requested(
        self,
        message: ShipyardView.BuyShipRequested,
    ) -> None:
        self.run_worker(self._execute_buy_ship(message.ship_type, message.waypoint_symbol))

    async def _execute_buy_ship(self, ship_type: str, waypoint_symbol: str) -> None:
        await self.store.purchase_ship(ship_type, waypoint_symbol)
        self._refresh_all_views()

    def on_shipyard_view_repair_quote_requested(
        self,
        message: ShipyardView.RepairQuoteRequested,
    ) -> None:
        self.run_worker(self._fetch_repair_quote(message.ship_symbol))

    async def _fetch_repair_quote(self, ship_symbol: str) -> None:
        try:
            quote = await self.client.get_repair(ship_symbol)
            if isinstance(quote, dict):
                self._repair_quotes[ship_symbol] = quote
        except ApiError as exc:
            await self.event_bus.publish(
                ApiErrorEvent(
                    message=exc.message,
                    status_code=exc.status_code,
                    code=exc.code,
                    ship_symbol=ship_symbol,
                    data=exc.data,
                )
            )
        self._refresh_all_views()

    def on_shipyard_view_repair_ship_requested(
        self,
        message: ShipyardView.RepairShipRequested,
    ) -> None:
        self.run_worker(self._execute_repair_ship(message.ship_symbol))

    async def _execute_repair_ship(self, ship_symbol: str) -> None:
        await self.procedure_runner.pause_for_manual(ship_symbol)
        await self.store.repair_ship(ship_symbol)
        self._repair_quotes.pop(ship_symbol, None)
        self._refresh_all_views()

    def on_shipyard_view_scrap_quote_requested(
        self,
        message: ShipyardView.ScrapQuoteRequested,
    ) -> None:
        self.run_worker(self._fetch_scrap_quote(message.ship_symbol))

    async def _fetch_scrap_quote(self, ship_symbol: str) -> None:
        try:
            quote = await self.client.get_scrap(ship_symbol)
            if isinstance(quote, dict):
                self._scrap_quotes[ship_symbol] = quote
        except ApiError as exc:
            await self.event_bus.publish(
                ApiErrorEvent(
                    message=exc.message,
                    status_code=exc.status_code,
                    code=exc.code,
                    ship_symbol=ship_symbol,
                    data=exc.data,
                )
            )
        self._refresh_all_views()

    def on_shipyard_view_scrap_ship_requested(
        self,
        message: ShipyardView.ScrapShipRequested,
    ) -> None:
        self._start_scrap_confirm()

    async def _execute_scrap_ship(self, ship_symbol: str) -> None:
        await self.procedure_runner.pause_for_manual(ship_symbol)
        await self.store.scrap_ship(ship_symbol)
        self._scrap_quotes.pop(ship_symbol, None)
        self._schedule_refresh()

    def on_shipyard_view_install_module_requested(
        self,
        message: ShipyardView.InstallModuleRequested,
    ) -> None:
        self.run_worker(self._execute_install_module(message.ship_symbol, message.module_symbol))

    async def _execute_install_module(self, ship_symbol: str, module_symbol: str) -> None:
        await self.procedure_runner.pause_for_manual(ship_symbol)
        await self.store.install_module(ship_symbol, module_symbol)
        self._refresh_all_views()

    def on_shipyard_view_remove_module_requested(
        self,
        message: ShipyardView.RemoveModuleRequested,
    ) -> None:
        self.run_worker(self._execute_remove_module(message.ship_symbol, message.module_symbol))

    async def _execute_remove_module(self, ship_symbol: str, module_symbol: str) -> None:
        await self.procedure_runner.pause_for_manual(ship_symbol)
        await self.store.remove_module(ship_symbol, module_symbol)
        self._refresh_all_views()

    def on_shipyard_view_install_mount_requested(
        self,
        message: ShipyardView.InstallMountRequested,
    ) -> None:
        self.run_worker(self._execute_install_mount(message.ship_symbol, message.mount_symbol))

    async def _execute_install_mount(self, ship_symbol: str, mount_symbol: str) -> None:
        await self.procedure_runner.pause_for_manual(ship_symbol)
        await self.store.install_mount(ship_symbol, mount_symbol)
        self._refresh_all_views()

    def on_shipyard_view_remove_mount_requested(
        self,
        message: ShipyardView.RemoveMountRequested,
    ) -> None:
        self.run_worker(self._execute_remove_mount(message.ship_symbol, message.mount_symbol))

    async def _execute_remove_mount(self, ship_symbol: str, mount_symbol: str) -> None:
        await self.procedure_runner.pause_for_manual(ship_symbol)
        await self.store.remove_mount(ship_symbol, mount_symbol)
        self._refresh_all_views()


def main() -> None:
    """Entrypoint for the `forktraders-tui` console script."""
    parser = argparse.ArgumentParser(description="ForkTraders CRT-Deck TUI")
    parser.add_argument(
        "--profile",
        help="Named profile from ~/.config/forktraders-tui/profiles.json",
    )
    args, _ = parser.parse_known_args()
    store = ProfileStore()
    profile = store.load(args.profile) if args.profile else None
    app = ForkTradersTuiApp(profile=profile, profile_store=store)
    app.run()


if __name__ == "__main__":
    main()
