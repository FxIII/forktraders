"""SectorRadar widget: ASCII 2D coordinate map + selectable waypoint DataTable."""

from __future__ import annotations

from collections.abc import Callable
import math
from typing import TYPE_CHECKING, Any

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.widgets import DataTable, Static

from forktraders_tui.procedures.lib.nav import estimate_fuel
from forktraders_tui.ui.widgets.paged_table import PagedDataTable, apply_page_boundary

if TYPE_CHECKING:
    from forktraders_tui.store import StateStore

_HINT_LOWER = "abcdefghijklmnopqrstuvwxyz"
HINT_LETTERS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
_NON_ASTEROID_FIRST = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUV"


def _asteroid_quadrant(wp: dict[str, Any]) -> str:
    x = float(wp.get("x", 0))
    y = float(wp.get("y", 0))
    if y >= 0:
        return "W" if x < 0 else "X"
    return "Y" if x < 0 else "Z"


def _generate_hint_codes(count: int) -> list[str]:
    if count <= len(HINT_LETTERS):
        return list(HINT_LETTERS[:count])
    if count <= len(_HINT_LOWER) * len(_HINT_LOWER):
        first_pool, second_pool = _HINT_LOWER, _HINT_LOWER
    elif count <= len(_HINT_LOWER) * len(HINT_LETTERS):
        first_pool, second_pool = _HINT_LOWER, HINT_LETTERS
    else:
        first_pool, second_pool = HINT_LETTERS, HINT_LETTERS
    codes: list[str] = []
    for a in first_pool:
        for b in second_pool:
            codes.append(f"{a}{b}")
            if len(codes) >= count:
                return codes
    return codes


def _organize_waypoints_and_codes(
    waypoints: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Order non-asteroid roots (+ orbitals) first, asteroids last, and assign stable hint codes."""
    non_asteroids = [w for w in waypoints if str(w.get("type") or "") != "ASTEROID"]
    asteroids = [w for w in waypoints if str(w.get("type") or "") == "ASTEROID"]

    by_sym: dict[str, dict[str, Any]] = {}
    for w in non_asteroids:
        sym = str(w.get("symbol") or "")
        if sym:
            by_sym[sym] = w

    children_by_parent: dict[str, list[dict[str, Any]]] = {}
    roots: list[dict[str, Any]] = []
    for w in non_asteroids:
        parent = str(w.get("orbits") or "")
        if parent and parent in by_sym:
            children_by_parent.setdefault(parent, []).append(w)
        else:
            roots.append(w)

    ordered: list[dict[str, Any]] = []
    codes: dict[str, str] = {}

    if len(roots) <= len(_NON_ASTEROID_FIRST):
        root_prefixes = list(_NON_ASTEROID_FIRST[: len(roots)])
    else:
        root_prefixes = [
            f"{a}{b}"
            for a in _NON_ASTEROID_FIRST
            for b in HINT_LETTERS
        ][: len(roots)]

    for prefix, root in zip(root_prefixes, roots):
        rsym = str(root.get("symbol") or "")
        kids = children_by_parent.get(rsym, [])
        ordered.append(root)
        if not kids:
            if rsym:
                codes[rsym] = prefix
        else:
            group = [root, *kids]
            sub_codes = _generate_hint_codes(len(group))
            for sub, item in zip(sub_codes, group):
                isym = str(item.get("symbol") or "")
                if isym:
                    codes[isym] = f"{prefix}{sub}"
            ordered.extend(kids)

    for q in ("W", "X", "Y", "Z"):
        q_asts = [a for a in asteroids if _asteroid_quadrant(a) == q]
        q_codes = _generate_hint_codes(len(q_asts))
        for sub, ast in zip(q_codes, q_asts):
            ordered.append(ast)
            asym = str(ast.get("symbol") or "")
            if asym:
                codes[asym] = f"{q}{sub}"

    return ordered, codes


def _hint_cell(letter: str | None, *, active: bool = False) -> Text:
    if letter:
        style = "bold #ffb000" if active else "#4a7360"
        return Text(f"{letter:<3}", style=style)
    return Text("   ")

_WAYPOINT_ICONS: dict[str, tuple[str, str]] = {
    "PLANET": ("●", "#39ff9c"),
    "GAS_GIANT": ("◎", "#40e0d0"),
    "MOON": ("○", "#c6f5de"),
    "ORBITAL_STATION": ("◈", "#40e0d0"),
    "JUMP_GATE": ("⬡", "#ffb000"),
    "ASTEROID": ("✦", "#ffb000"),
    "ENGINEERED_ASTEROID": ("✦", "#ffb000"),
    "ASTEROID_FIELD": ("✦", "#ffb000"),
    "ASTEROID_BASE": ("❖", "#ffb000"),
    "FUEL_STATION": ("◆", "#39ff9c"),
    "NEBULA": ("░", "#40e0d0"),
    "DEBRIS_FIELD": ("×", "#ff4d4d"),
    "GRAVITY_WELL": ("※", "#ff4d4d"),
}


def _short_wp(symbol: str) -> str:
    parts = symbol.split("-")
    return parts[-1] if len(parts) >= 3 else symbol


def _distance(x1: float, y1: float, x2: float, y2: float) -> int:
    return round(math.hypot(x2 - x1, y2 - y1))


def _is_cruise_reachable(dist: int, fuel_current: int, fuel_capacity: int) -> bool:
    """Return True if waypoint is reachable in CRUISE (or ship is a probe)."""
    if fuel_capacity <= 0 or dist <= 0:
        return True
    return estimate_fuel(dist, "CRUISE", fuel_capacity=fuel_capacity) <= fuel_current


def _apply_reach_style(style: str, reachable_in_cruise: bool) -> str:
    """Apply subtle dimming when a waypoint is reachable only in DRIFT."""
    if reachable_in_cruise:
        return style
    base = style.removeprefix("bold ").strip()
    return f"dim {base}" if not base.startswith("dim ") else base


def _active_ship_fuel_origin(
    waypoints: list[dict[str, Any]],
    ships: dict[str, dict[str, Any]],
    selected_ship: str | None,
) -> tuple[float, float, int, int] | None:
    """Return `(x, y, fuel_current, fuel_capacity)` for `selected_ship` if in `waypoints`."""
    if not selected_ship or selected_ship not in ships:
        return None
    ship = ships[selected_ship]
    nav = ship.get("nav", {}) if isinstance(ship.get("nav"), dict) else {}
    wp_sym = nav.get("waypointSymbol")
    fuel = ship.get("fuel", {}) if isinstance(ship.get("fuel"), dict) else {}
    fuel_current = int(fuel.get("current") or 0)
    fuel_capacity = int(fuel.get("capacity") or 0)
    for wp in waypoints:
        if wp.get("symbol") == wp_sym:
            return (float(wp.get("x", 0)), float(wp.get("y", 0)), fuel_current, fuel_capacity)
    return None


def render_radar_map(
    waypoints: list[dict[str, Any]],
    ships: dict[str, dict[str, Any]],
    *,
    selected_waypoint: str | None = None,
    selected_ship: str | None = None,
    width: int = 42,
    height: int = 15,
) -> Text:
    """Render an ASCII/Unicode 2D sector radar grid as a Rich `Text` object."""
    width = max(16, width)
    height = max(7, height)

    if not waypoints:
        empty = Text("NO SECTOR TELEMETRY\n\nSelect a ship or refresh system.", style="#5e8f79")
        return empty

    xs = [float(wp.get("x", 0)) for wp in waypoints]
    ys = [float(wp.get("y", 0)) for wp in waypoints]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)

    span_x = max(max_x - min_x, 1.0)
    span_y = max(max_y - min_y, 1.0)
    # Add 10% padding so edge waypoints stay cleanly inside the grid
    pad_x = span_x * 0.1
    pad_y = span_y * 0.1
    min_x -= pad_x
    max_x += pad_x
    min_y -= pad_y
    max_y += pad_y

    def to_grid(x: float, y: float) -> tuple[int, int]:
        gx = round((x - min_x) / (max_x - min_x) * (width - 1))
        # Flip Y so +Y is up
        gy = round((max_y - y) / (max_y - min_y) * (height - 1))
        return max(0, min(width - 1, gx)), max(0, min(height - 1, gy))

    # Background grid with subtle crosshair at origin (0, 0)
    grid: list[list[tuple[str, str]]] = [
        [("·", "#162a22") for _ in range(width)] for _ in range(height)
    ]
    if min_x <= 0 <= max_x and min_y <= 0 <= max_y:
        ox, oy = to_grid(0.0, 0.0)
        for col in range(width):
            grid[oy][col] = ("─", "#1b3329")
        for row in range(height):
            grid[row][ox] = ("│", "#1b3329")
        grid[oy][ox] = ("┼", "#28503f")

    if any(str(w.get("type") or "") == "ASTEROID" for w in waypoints):
        grid[0][0] = ("W", "bold #ffb000")
        grid[0][width - 1] = ("X", "bold #ffb000")
        grid[height - 1][0] = ("Y", "bold #ffb000")
        grid[height - 1][width - 1] = ("Z", "bold #ffb000")

    wp_coords: dict[str, tuple[int, int]] = {}
    selected_pos: tuple[int, int] | None = None
    fuel_origin = _active_ship_fuel_origin(waypoints, ships, selected_ship)

    for wp in waypoints:
        sym = str(wp.get("symbol") or "")
        wp_type = str(wp.get("type") or "")
        wx = float(wp.get("x", 0))
        wy = float(wp.get("y", 0))
        gx, gy = to_grid(wx, wy)
        wp_coords[sym] = (gx, gy)
        icon, color = _WAYPOINT_ICONS.get(wp_type, ("•", "#39ff9c"))
        if fuel_origin is not None:
            sx, sy, fuel_cur, fuel_cap = fuel_origin
            reachable = _is_cruise_reachable(_distance(sx, sy, wx, wy), fuel_cur, fuel_cap)
            color = _apply_reach_style(color, reachable)
        if sym == selected_waypoint:
            selected_pos = (gx, gy)
        else:
            grid[gy][gx] = (icon, color)

    # Overlay ships at their waypoint positions
    for ship_sym, ship in ships.items():
        nav = ship.get("nav", {}) if isinstance(ship.get("nav"), dict) else {}
        wp_sym = str(nav.get("waypointSymbol") or "")
        pos = wp_coords.get(wp_sym)
        if pos is None:
            continue
        sx, sy = pos
        if ship_sym == selected_ship:
            grid[sy][sx] = ("★", "bold #39ff9c")
        elif grid[sy][sx][0] != "★":
            grid[sy][sx] = ("▲", "bold #40e0d0")

    # Highlight selected waypoint on top with brackets if room permits
    if selected_pos is not None and selected_waypoint is not None:
        sx, sy = selected_pos
        wp_obj = next((w for w in waypoints if w.get("symbol") == selected_waypoint), None)
        wp_type = str(wp_obj.get("type") or "") if wp_obj else ""
        icon, _ = _WAYPOINT_ICONS.get(wp_type, ("•", "#39ff9c"))
        if grid[sy][sx][0] in ("★", "▲"):
            icon = grid[sy][sx][0]
        grid[sy][sx] = (icon, "bold #090d0c on #39ff9c")
        if sx - 1 >= 0:
            grid[sy][sx - 1] = ("[", "bold #ffb000")
        if sx + 1 < width:
            grid[sy][sx + 1] = ("]", "bold #ffb000")

    out = Text()
    for r_idx, row in enumerate(grid):
        for ch, style in row:
            out.append(ch, style=style)
        if r_idx < height - 1:
            out.append("\n")
    return out


class SectorRadar(Horizontal):
    """Split view with ASCII 2D sector map on the left and selectable waypoint table on the right."""

    class WaypointSelected(Message):
        """Posted when a waypoint is highlighted or selected in the radar table."""

        def __init__(self, waypoint_symbol: str) -> None:
            super().__init__()
            self.waypoint_symbol = waypoint_symbol

    def __init__(
        self,
        *,
        id: str | None = "sector-radar",
        page_size: int | None = None,
    ) -> None:
        super().__init__(id=id)
        self._system_symbol: str = "---"
        self._waypoints: list[dict[str, Any]] = []
        self._permanent_codes: dict[str, str] = {}
        self._ships: dict[str, dict[str, Any]] = {}
        self._selected_waypoint: str | None = None
        self._selected_ship: str | None = None
        self._row_symbols: list[str] = []
        self._table_signature: tuple[Any, ...] | None = None
        self._page_size: int | None = page_size
        self._page: int = 0
        self._hints: dict[str, str] = {}
        self._hint_prefix: str = ""
        self._syncing: bool = False

    def compose(self) -> ComposeResult:
        with Vertical(id="radar-map-pane"):
            yield Static("SECTOR RADAR", id="radar-header", classes="panel-header")
            yield Static("", id="radar-canvas")
            yield Static("", id="radar-legend")
        with Vertical(id="radar-waypoints-pane"):
            yield Static("WAYPOINTS", id="waypoints-header", classes="panel-header")
            yield PagedDataTable(id="waypoints-table", cursor_type="row")

    def on_mount(self) -> None:
        table = self.query_one("#waypoints-table", DataTable)
        table.add_column("", width=4, key="_hint")
        table.add_columns("SYMBOL", "TYPE", "COORDS", "DIST", "TRAITS")
        self._render_map()

    def on_resize(self) -> None:
        if not self.is_mounted:
            return
        if self._waypoints:
            page_size = self._effective_page_size()
            total_pages = max(1, math.ceil(len(self._waypoints) / page_size))
            self._page = min(self._page, total_pages - 1)
            self._update_waypoints_header(total_pages)
            ship_x, ship_y = self._active_ship_coords()
            if self._table_signature is None or self._table_signature[6] != page_size:
                self._table_signature = None
                self._rebuild_table(ship_x, ship_y)
        self._render_map()

    def _effective_page_size(self) -> int:
        if self._page_size is not None and self._page_size > 0:
            return self._page_size
        if self.is_mounted:
            height = self.query_one("#waypoints-table", DataTable).size.height
            if height > 3:
                return max(4, height - 2)
        return 8

    def _total_pages(self) -> int:
        page_size = self._effective_page_size()
        return max(1, math.ceil(len(self._waypoints) / page_size))

    def _update_waypoints_header(self, total_pages: int) -> None:
        base = f"WAYPOINTS ({len(self._waypoints)})"
        text = f"{base} ({self._page + 1}/{total_pages})" if total_pages > 1 else base
        self.query_one("#waypoints-header", Static).update(text)

    def _step_page(self, delta: int) -> tuple[int, int]:
        total_pages = self._total_pages()
        self._page = (self._page + delta) % total_pages
        if self.is_mounted:
            self._table_signature = None
            self._update_waypoints_header(total_pages)
            ship_x, ship_y = self._active_ship_coords()
            self._rebuild_table(ship_x, ship_y)
        return (self._page + 1, total_pages)

    def next_page(self) -> tuple[int, int]:
        """Advance to the next waypoints page (wrapping to page 1)."""
        return self._step_page(1)

    def prev_page(self) -> tuple[int, int]:
        """Go to the previous waypoints page (wrapping to the last page)."""
        return self._step_page(-1)

    def set_hints(
        self,
        hints: dict[str, str] | None = None,
        *,
        predicate: Callable[[dict[str, Any]], bool] | None = None,
    ) -> dict[str, str]:
        """Assign or apply global a..z hints across all waypoint pages and return `{letter: waypoint_symbol}`."""
        if hints is not None:
            valid_syms = {
                str(w.get("symbol") or "") for w in self._waypoints if w.get("symbol")
            }
            self._hints = {
                wp: letter for wp, letter in hints.items() if wp in valid_syms
            }
        else:
            assigned: dict[str, str] = {}
            for wp in self._waypoints:
                sym = str(wp.get("symbol") or "")
                if not sym:
                    continue
                if predicate is not None and not predicate(wp):
                    continue
                code = self._permanent_codes.get(sym)
                if code:
                    assigned[sym] = code
            self._hints = assigned

        if self.is_mounted:
            self._table_signature = None
            ship_x, ship_y = self._active_ship_coords()
            self._rebuild_table(ship_x, ship_y)

        return {letter: wp_sym for wp_sym, letter in self._hints.items()}

    def set_hint_prefix(self, prefix: str) -> None:
        """Dim hints not matching `prefix` during multi-char chord entry."""
        if self._hint_prefix == prefix:
            return
        self._hint_prefix = prefix
        if self.is_mounted:
            self._table_signature = None
            ship_x, ship_y = self._active_ship_coords()
            self._rebuild_table(ship_x, ship_y)

    def clear_hints(self) -> None:
        """Remove all active waypoint hint badges."""
        self._hints = {}
        self._hint_prefix = ""
        if self.is_mounted:
            self._table_signature = None
            ship_x, ship_y = self._active_ship_coords()
            self._rebuild_table(ship_x, ship_y)

    def update_sector(
        self,
        system_symbol: str,
        waypoints: list[dict[str, Any]],
        ships: dict[str, dict[str, Any]],
        *,
        selected_waypoint: str | None = None,
        selected_ship: str | None = None,
    ) -> None:
        """Update sector waypoints, fleet overlay, and table rows."""
        self._system_symbol = system_symbol or "---"
        self._waypoints, self._permanent_codes = _organize_waypoints_and_codes(list(waypoints))
        self._ships = dict(ships)
        self._selected_ship = selected_ship
        if selected_waypoint is not None:
            self._selected_waypoint = selected_waypoint
        elif self._selected_waypoint not in {w.get("symbol") for w in self._waypoints}:
            self._selected_waypoint = (
                str(self._waypoints[0]["symbol"])
                if self._waypoints and self._waypoints[0].get("symbol")
                else None
            )

        if not self.is_mounted:
            return

        self.query_one("#radar-header", Static).update(
            f"SECTOR RADAR // {self._system_symbol}"
        )
        page_size = self._effective_page_size()
        total_pages = max(1, math.ceil(len(self._waypoints) / page_size))
        self._page = min(self._page, total_pages - 1)
        self._update_waypoints_header(total_pages)

        # Active ship coordinates for distance calculation
        ship_x, ship_y = self._active_ship_coords()
        sig = (
            self._system_symbol,
            tuple(str(w.get("symbol") or "") for w in self._waypoints),
            self._selected_ship,
            ship_x,
            ship_y,
            self._page,
            page_size,
            tuple(sorted(self._hints.items())),
            self._hint_prefix,
        )

        if sig != self._table_signature:
            self._table_signature = sig
            self._rebuild_table(ship_x, ship_y)
        elif self._selected_waypoint and self._selected_waypoint in self._row_symbols:
            table = self.query_one("#waypoints-table", DataTable)
            target_row = self._row_symbols.index(self._selected_waypoint)
            if table.cursor_row != target_row:
                self._syncing = True
                try:
                    with table.prevent(DataTable.RowHighlighted, DataTable.RowSelected):
                        table.move_cursor(row=target_row)
                finally:
                    self._syncing = False

        self._render_map()

    def update_from_store(self, store: StateStore) -> None:
        """Convenience updater pulling active system, waypoints, and ships from `StateStore`."""
        selected_ship = store.selected_ship_symbol
        sys_sym = ""
        if selected_ship and selected_ship in store.ships:
            sys_sym = str(store.ships[selected_ship].get("nav", {}).get("systemSymbol") or "")
        if not sys_sym and store.waypoints:
            sys_sym = next(iter(store.waypoints))
        waypoints = store.waypoints.get(sys_sym, [])
        self.update_sector(
            sys_sym or "---",
            waypoints,
            store.ships,
            selected_waypoint=store.selected_waypoint_symbol,
            selected_ship=selected_ship,
        )

    def _active_ship_coords(self) -> tuple[float | None, float | None]:
        if not self._selected_ship or self._selected_ship not in self._ships:
            return (None, None)
        ship = self._ships[self._selected_ship]
        wp_sym = ship.get("nav", {}).get("waypointSymbol")
        for wp in self._waypoints:
            if wp.get("symbol") == wp_sym:
                return (float(wp.get("x", 0)), float(wp.get("y", 0)))
        return (None, None)

    def _rebuild_table(self, ship_x: float | None, ship_y: float | None) -> None:
        table = self.query_one("#waypoints-table", DataTable)
        prev_row = table.cursor_coordinate.row if table.row_count > 0 else 0
        page_size = self._effective_page_size()
        total_pages = max(1, math.ceil(len(self._waypoints) / page_size))
        self._page = min(self._page, total_pages - 1)
        start = self._page * page_size
        page_waypoints = self._waypoints[start : start + page_size]
        permanent_letters = self._permanent_codes

        self._syncing = True
        try:
            with table.prevent(DataTable.RowHighlighted, DataTable.RowSelected):
                table.clear(columns=False)
                self._row_symbols = []
                for wp in page_waypoints:
                    sym = str(wp.get("symbol") or "")
                    wp_type = str(wp.get("type") or "")
                    x = float(wp.get("x", 0))
                    y = float(wp.get("y", 0))
                    dist_str = (
                        str(_distance(ship_x, ship_y, x, y))
                        if ship_x is not None and ship_y is not None
                        else "-"
                    )
                    traits_raw = wp.get("traits", [])
                    trait_names = [
                        str(t.get("symbol") or "")
                        for t in traits_raw
                        if isinstance(t, dict) and t.get("symbol")
                    ]
                    traits_str = ", ".join(trait_names[:3])
                    if len(trait_names) > 3:
                        traits_str += f" +{len(trait_names) - 3}"

                    self._row_symbols.append(sym)
                    is_child = bool(wp.get("orbits")) and wp_type != "ASTEROID"
                    active_hint = self._hints.get(sym)
                    is_lit = active_hint is not None and (
                        not self._hint_prefix or active_hint.startswith(self._hint_prefix)
                    )
                    table.add_row(
                        _hint_cell(
                            active_hint or permanent_letters.get(sym),
                            active=is_lit,
                        ),
                        f" {_short_wp(sym)}" if is_child else _short_wp(sym),
                        f" {wp_type}" if is_child else wp_type,
                        f"({int(x)},{int(y)})",
                        dist_str,
                        traits_str,
                        key=sym,
                    )

                if self._selected_waypoint and self._selected_waypoint in self._row_symbols:
                    table.move_cursor(row=self._row_symbols.index(self._selected_waypoint))
                elif table.row_count > 0:
                    table.move_cursor(row=min(prev_row, table.row_count - 1))
        finally:
            self._syncing = False

    def _render_map(self) -> None:
        if not self.is_mounted:
            return
        canvas = self.query_one("#radar-canvas", Static)
        legend = self.query_one("#radar-legend", Static)

        map_w = max(24, (canvas.size.width or 44) - 2)
        map_h = max(10, (canvas.size.height or 16))
        rendered = render_radar_map(
            self._waypoints,
            self._ships,
            selected_waypoint=self._selected_waypoint,
            selected_ship=self._selected_ship,
            width=map_w,
            height=map_h,
        )
        canvas.update(rendered)

        wp_obj = next(
            (w for w in self._waypoints if w.get("symbol") == self._selected_waypoint),
            None,
        )
        if wp_obj:
            sym = str(wp_obj.get("symbol") or "---")
            wp_type = str(wp_obj.get("type") or "---")
            x, y = int(wp_obj.get("x", 0)), int(wp_obj.get("y", 0))
            legend_text = Text()
            legend_text.append("SEL ", style="#5e8f79")
            legend_text.append(f"{sym} ", style="bold #ffb000")
            legend_text.append(f"{wp_type} ({x},{y})\n", style="#40e0d0")
            legend_text.append("★ Ship  ▲ Fleet  ● Planet  ◈ Station  ✦ Ast  ⬡ Gate", style="#5e8f79")
            legend.update(legend_text)
        else:
            legend.update(
                Text("★ Active Ship  ▲ Fleet  ● Planet  ◈ Station  ✦ Ast  ⬡ Gate", style="#5e8f79")
            )

    def on_paged_data_table_page_boundary(self, event: PagedDataTable.PageBoundary) -> None:
        if event.table.id != "waypoints-table":
            return
        apply_page_boundary(
            event,
            self._total_pages(),
            self._step_page,
            on_row_moved=self._handle_row_event,
        )

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if self._syncing:
            return
        self._handle_row_event(event.cursor_row)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if self._syncing:
            return
        self._handle_row_event(event.cursor_row)

    def _handle_row_event(self, row_index: int) -> None:
        if 0 <= row_index < len(self._row_symbols):
            wp_sym = self._row_symbols[row_index]
            if wp_sym != self._selected_waypoint:
                self._selected_waypoint = wp_sym
                self._render_map()
                self.post_message(self.WaypointSelected(wp_sym))
