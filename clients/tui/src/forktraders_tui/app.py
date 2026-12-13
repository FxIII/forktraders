"""ForkTradersTuiApp: Textual CRT Telemetry Deck application and entrypoint."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches
from textual.widgets import Button, ContentSwitcher, Footer, Input

from forktraders_tui.client import ApiError, SocketIOClient, SpaceTradersClient
from forktraders_tui.config import ProfileStore, TuiProfile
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
from forktraders_tui.procedures.loader import ProcedureLoadError, load_procedure_from_file
from forktraders_tui.procedures.protocol import ProcedureRunner
from forktraders_tui.store import StateStore
from forktraders_tui.ui.modals.amount_modal import AmountModal
from forktraders_tui.ui.modals.flight_mode_modal import FlightModeModal
from forktraders_tui.ui.modals.jump_warp_modal import JumpWarpModal
from forktraders_tui.ui.modals.login_modal import LoginModal
from forktraders_tui.ui.modals.procedure_modal import ProcedureModal
from forktraders_tui.ui.widgets.comms_log import CommsLog
from forktraders_tui.ui.widgets.contract_view import ContractView
from forktraders_tui.ui.widgets.fleet_roster import FleetRoster
from forktraders_tui.ui.widgets.header_bar import HeaderBar
from forktraders_tui.ui.widgets.market_view import MarketView
from forktraders_tui.ui.widgets.sector_radar import SectorRadar
from forktraders_tui.ui.widgets.ship_bridge import ShipBridge
from forktraders_tui.ui.widgets.shipyard_view import ShipyardView

_TAB_BUTTONS: tuple[tuple[str, str, str], ...] = (
    ("ops-view", "tab-ops", "[1] OPS & RADAR"),
    ("market-view", "tab-market", "[2] MARKET & CARGO"),
    ("contract-view", "tab-contracts", "[3] CONTRACTS"),
    ("shipyard-view", "tab-shipyard", "[4] SHIPYARD & FIT"),
)

_TAB_IDS_BY_BUTTON: dict[str, str] = {btn_id: tab_id for tab_id, btn_id, _ in _TAB_BUTTONS}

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
        Binding("s", "bridge_cmd('survey')", "Survey", show=False),
        Binding("p", "bridge_cmd('siphon')", "Siphon", show=False),
        Binding("r", "bridge_cmd('refuel')", "Refuel", show=False),
        Binding("c", "bridge_cmd('chart')", "Chart", show=False),
        Binding("x", "bridge_cmd('scan')", "Scan", show=False),
        Binding("w", "bridge_cmd('warp')", "Warp", show=False),
        Binding("j", "bridge_cmd('jump')", "Jump", show=False),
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
        )
        self.procedure_runner = procedure_runner or ProcedureRunner(self.store, self.event_bus)

        self._active_tab: str = "ops-view"
        self._repair_quotes: dict[str, dict[str, Any]] = {}
        self._scrap_quotes: dict[str, dict[str, Any]] = {}
        self._unsubscribers: list[Callable[[], None]] = []
        self._refresh_scheduled: bool = False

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
        yield CommsLog(id="comms-log")
        yield Footer()

    def on_mount(self) -> None:
        for btn in self.query("#tab-bar Button, #main-split Button"):
            btn.can_focus = False
        for log_view in self.query("#comms-log RichLog"):
            log_view.can_focus = False
        self._unsubscribers.append(self.event_bus.subscribe_all(self._on_bus_event))
        self.set_interval(1.0, self._on_tick)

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
            base.query_one("#ship-bridge", ShipBridge).update_from_store(
                self.store,
                procedure_runner=self.procedure_runner,
            )
            base.query_one("#sector-radar", SectorRadar).update_from_store(self.store)

            ship = self._selected_ship()
            ship_sym = self.store.selected_ship_symbol
            wp_sym = self._active_waypoint_symbol()

            if self._active_tab == "market-view":
                has_ship_here = bool(
                    wp_sym
                    and any(
                        s.get("nav", {}).get("waypointSymbol") == wp_sym
                        for s in self.store.ships.values()
                    )
                )
                market = self.store.markets.get(wp_sym) if wp_sym else None
                base.query_one("#market-view", MarketView).update(
                    ship,
                    market,
                    waypoint_symbol=wp_sym,
                    has_ship_present=has_ship_here,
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
        except NoMatches:
            return

    # ------------------------------------------------------------------
    # Navigation & keybinding actions
    # ------------------------------------------------------------------

    def action_switch_tab(self, tab_id: str) -> None:
        if isinstance(self.focused, Input):
            return
        base = self._base_screen()
        if base is None:
            return
        self._active_tab = tab_id
        base.query_one("#right-pane", ContentSwitcher).current = tab_id

        for tid, btn_id, _ in _TAB_BUTTONS:
            btn = base.query_one(f"#{btn_id}", Button)
            if tid == tab_id:
                btn.add_class("-active")
            else:
                btn.remove_class("-active")

        self._refresh_all_views()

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
        if isinstance(self.focused, Input):
            return
        symbols = list(self.store.ships.keys())
        if not symbols:
            return
        cur = self.store.selected_ship_symbol
        idx = symbols.index(cur) if cur in symbols else 0
        next_sym = symbols[(idx + delta) % len(symbols)]
        self.on_fleet_roster_ship_selected(FleetRoster.ShipSelected(next_sym))

    def action_bridge_cmd(self, command: str) -> None:
        if isinstance(self.focused, Input):
            return
        if self._active_tab != "ops-view" and command != "procedure":
            return
        if self._active_tab == "contract-view" and command == "procedure":
            return
        ship_sym = self.store.selected_ship_symbol
        if not ship_sym:
            return
        self._handle_bridge_command(command, ship_sym, self.store.selected_waypoint_symbol)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id or ""
        if btn_id in _TAB_IDS_BY_BUTTON:
            event.stop()
            self.action_switch_tab(_TAB_IDS_BY_BUTTON[btn_id])

    # ------------------------------------------------------------------
    # FleetRoster & SectorRadar messages
    # ------------------------------------------------------------------

    def on_fleet_roster_ship_selected(self, message: FleetRoster.ShipSelected) -> None:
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
            path = str(result.get("path") or "").strip()
            try:
                procedure = load_procedure_from_file(path)
            except (ProcedureLoadError, Exception) as exc:
                await self.event_bus.publish(
                    LogMessage(
                        message=f"Failed to load procedure '{path}': {exc}",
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
        self.run_worker(self._execute_scrap_ship(message.ship_symbol))

    async def _execute_scrap_ship(self, ship_symbol: str) -> None:
        await self.procedure_runner.pause_for_manual(ship_symbol)
        await self.store.scrap_ship(ship_symbol)
        self._scrap_quotes.pop(ship_symbol, None)
        self._refresh_all_views()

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
    app = ForkTradersTuiApp()
    app.run()


if __name__ == "__main__":
    main()
