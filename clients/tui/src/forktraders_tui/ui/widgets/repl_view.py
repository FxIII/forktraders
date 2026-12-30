"""Interactive async Python REPL tab for ForkTraders TUI."""

from __future__ import annotations

import ast
import asyncio
from collections.abc import Callable
import contextlib
import io
import json
import pprint
import traceback
from typing import Any

from box import Box, BoxList
from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches
from textual.message import Message
from textual.widgets import RichLog, Static, TextArea

from forktraders_tui.procedures import lib as proc_lib
from forktraders_tui.procedures.fsm import _resolve_di_call
from forktraders_tui.query import QueryList, wrap_box


def _collect_top_level_names(body: list[ast.stmt]) -> list[str]:
    """Collect variable/function/class names assigned at the top level of a snippet."""
    names: list[str] = []
    seen: set[str] = set()

    def _add(name: str) -> None:
        if name and name != "__repl_fn" and name not in seen:
            seen.add(name)
            names.append(name)

    def _from_target(target: ast.expr) -> None:
        if isinstance(target, ast.Name):
            _add(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                _from_target(elt)
        elif isinstance(target, ast.Starred):
            _from_target(target.value)

    for stmt in body:
        if isinstance(stmt, ast.Assign):
            for t in stmt.targets:
                _from_target(t)
        elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
            _from_target(stmt.target)
        elif isinstance(stmt, ast.AugAssign):
            _from_target(stmt.target)
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            _add(stmt.name)
        elif isinstance(stmt, (ast.Import, ast.ImportFrom)):
            for alias in stmt.names:
                bound = alias.asname or alias.name.split(".")[0]
                if bound != "*":
                    _add(bound)
        elif isinstance(stmt, (ast.For, ast.AsyncFor)):
            _from_target(stmt.target)
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            for item in stmt.items:
                if item.optional_vars is not None:
                    _from_target(item.optional_vars)
    return names


async def execute_repl_code(
    code: str,
    namespace: dict[str, Any],
) -> tuple[bool, Any, str, str]:
    """Compile and execute a Python snippet with top-level `await` support.

    Returns ``(has_value, value, stdout_text, stderr_text)``.
    Mutations to top-level assigned names persist in ``namespace``.
    """
    source = code.strip()
    if not source:
        return (False, None, "", "")

    tree = ast.parse(source, filename="<repl>", mode="exec")
    body = list(tree.body)
    if not body:
        return (False, None, "", "")

    global_names = _collect_top_level_names(body)
    returns_value = isinstance(body[-1], ast.Expr)
    if returns_value:
        last_expr = body.pop()
        assert isinstance(last_expr, ast.Expr)
        body.append(ast.Return(value=last_expr.value))

    fn_body: list[ast.stmt] = []
    if global_names:
        fn_body.append(ast.Global(names=global_names))
    fn_body.extend(body)

    wrapper = ast.AsyncFunctionDef(
        name="__repl_fn",
        args=ast.arguments(
            posonlyargs=[],
            args=[],
            kwonlyargs=[],
            kw_defaults=[],
            defaults=[],
        ),
        body=fn_body,
        decorator_list=[],
        returns=None,
    )
    mod = ast.Module(body=[wrapper], type_ignores=[])
    ast.fix_missing_locations(mod)

    compiled = compile(mod, filename="<repl>", mode="exec")
    exec(compiled, namespace)
    fn = namespace.pop("__repl_fn")

    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
        result = await fn()

    has_value = returns_value and result is not None
    return (has_value, result, stdout_buf.getvalue(), stderr_buf.getvalue())


def _format_value(value: Any) -> str:
    display = value
    if isinstance(value, Box):
        display = value.to_dict()
    elif isinstance(value, BoxList):
        display = value.to_list()
    try:
        return pprint.pformat(display, width=100, sort_dicts=False)
    except Exception:
        return repr(display)


class _ReplTextArea(TextArea):
    """Multiline REPL editor: Enter runs, Shift+Enter / Ctrl+J inserts newline."""

    class Submitted(Message):
        def __init__(self, text_area: _ReplTextArea, value: str) -> None:
            super().__init__()
            self.text_area = text_area
            self.value = value

    async def _on_key(self, event: events.Key) -> None:
        if event.key == "enter":
            event.prevent_default()
            event.stop()
            self.post_message(self.Submitted(self, self.text))
            return
        if event.key in ("shift+enter", "ctrl+j", "alt+enter"):
            event.prevent_default()
            event.stop()
            row, col = self.cursor_location
            line = self.document.get_line(row)
            prefix = line[:col]
            indent = line[: len(line) - len(line.lstrip(" "))]
            if prefix.rstrip().endswith(":"):
                indent += "    "
            self.insert(f"\n{indent}")
            return
        await super()._on_key(event)


class ReplView(Vertical):
    """[6] REPL view: live async Python shell bound to the selected ship context."""

    can_focus = True

    def __init__(
        self,
        *,
        context_provider: Callable[[], dict[str, Any]] | None = None,
        id: str | None = None,
    ) -> None:
        super().__init__(id=id)
        self._context_provider = context_provider
        self._user_ns: dict[str, Any] = self._default_user_ns()
        self._reset_requested: bool = False
        self._history: list[str] = []
        self._history_index: int | None = None
        self._draft: str = ""
        self._running: bool = False

    def _default_user_ns(self) -> dict[str, Any]:
        return {
            "Box": Box,
            "BoxList": BoxList,
            "QueryList": QueryList,
            "wrap_box": wrap_box,
            "asyncio": asyncio,
            "json": json,
            "pprint": pprint.pprint,
            "pformat": pprint.pformat,
            "lib": proc_lib,
            "call": self.call_with_di,
            "reset": self.reset_namespace,
        }

    def call_with_di(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        """Invoke `fn` with live REPL scope Dependency Injection (sync or async)."""
        call_args, call_kwargs = _resolve_di_call(
            fn,
            self._build_exec_namespace,
            args,
            kwargs,
        )
        return fn(*call_args, **call_kwargs)

    def reset_namespace(self) -> str:
        """Clear user-defined variables in the REPL namespace."""
        self._user_ns = self._default_user_ns()
        self._reset_requested = True
        return "REPL namespace reset."

    def compose(self) -> ComposeResult:
        yield Static("REPL // ready", id="repl-header", markup=False)
        yield RichLog(id="repl-log", markup=False, highlight=False, wrap=True, auto_scroll=True)
        with Horizontal(id="repl-input-row"):
            yield Static(">>> ", id="repl-prompt", markup=False)
            yield _ReplTextArea(
                "",
                id="repl-input",
                soft_wrap=True,
                show_line_numbers=False,
            )

    def on_mount(self) -> None:
        try:
            self.query_one("#repl-log", RichLog).can_focus = False
        except NoMatches:
            pass
        self._write_banner()
        self.refresh_header()

    def _write_banner(self) -> None:
        try:
            log = self.query_one("#repl-log", RichLog)
        except NoMatches:
            return
        log.write("ForkTraders Python REPL (top-level await enabled)")
        log.write(
            "Live globals (Box/QueryList): ship, wp, wps, waypoints, agent, ships, markets, "
            "shipyards, constructions, surveys, contracts | api, client, proc, ctx, store, runner, bus, lib, call(), reset()"
        )
        log.write(
            "Focus: Esc esce dall'input (poi 1-6 cambia tab) | Enter esegue | "
            "Shift+Enter o Ctrl+J a capo | ↑↓ storia"
        )
        log.write("-" * 72)

    def refresh_header(self) -> None:
        try:
            header = self.query_one("#repl-header", Static)
        except NoMatches:
            return
        ctx_data = self._context_provider() if self._context_provider is not None else {}
        ship = ctx_data.get("ship")
        ship_sym = ship.get("symbol") if isinstance(ship, dict) else "NONE"
        wp = ctx_data.get("wp")
        wp_sym = wp.get("symbol") if isinstance(wp, dict) else "-"
        proc = ctx_data.get("proc")
        proc_name = type(proc).__name__ if proc is not None else "none"
        mode = "RUN" if self._running else "IDLE"
        header.update(
            f"REPL [{mode}] | ship={ship_sym}  wp={wp_sym}  proc={proc_name}  "
            "| Enter: run  Shift+Enter/Ctrl+J: newline  Esc: cmd mode  1-6: tab  Ctrl+L: clear"
        )

    def focus_input(self) -> None:
        try:
            inp = self.query_one("#repl-input", TextArea)
            inp.focus()
        except NoMatches:
            pass

    def clear_log(self) -> None:
        try:
            log = self.query_one("#repl-log", RichLog)
        except NoMatches:
            return
        log.clear()
        self._write_banner()

    def _build_exec_namespace(self) -> dict[str, Any]:
        ns = dict(self._user_ns)
        dynamic_keys: set[str] = set()
        if self._context_provider is not None:
            fresh = self._context_provider()
            dynamic_keys = set(fresh.keys())
            ns.update(
                {
                    k: (v if isinstance(v, (Box, QueryList)) else wrap_box(v))
                    for k, v in fresh.items()
                }
            )
        ns["_dynamic_keys"] = dynamic_keys
        return ns

    def _persist_namespace(self, exec_ns: dict[str, Any]) -> None:
        dynamic_keys = exec_ns.pop("_dynamic_keys", set())
        for key, value in exec_ns.items():
            if key in ("__builtins__", "__repl_fn"):
                continue
            if key in dynamic_keys and key not in self._user_ns:
                continue
            self._user_ns[key] = value

    async def execute_command(self, code: str) -> None:
        snippet = code.strip()
        if not snippet:
            return
        try:
            log = self.query_one("#repl-log", RichLog)
        except NoMatches:
            return

        lines = snippet.splitlines()
        log.write(f">>> {lines[0]}")
        for cont in lines[1:]:
            log.write(f"... {cont}")
        if not self._history or self._history[-1] != snippet:
            self._history.append(snippet)
        self._history_index = None
        self._draft = ""

        self._running = True
        self._reset_requested = False
        self.refresh_header()
        exec_ns = self._build_exec_namespace()
        try:
            has_value, value, out_text, err_text = await execute_repl_code(snippet, exec_ns)
            if not self._reset_requested:
                self._persist_namespace(exec_ns)
            if out_text:
                for line in out_text.rstrip("\n").splitlines():
                    log.write(line)
            if err_text:
                for line in err_text.rstrip("\n").splitlines():
                    log.write(f"[stderr] {line}")
            if has_value:
                for line in _format_value(value).splitlines():
                    log.write(line)
        except Exception:
            tb = traceback.format_exc()
            for line in tb.rstrip("\n").splitlines():
                log.write(line)
        finally:
            self._running = False
            self.refresh_header()

    def on__repl_text_area_submitted(self, event: _ReplTextArea.Submitted) -> None:
        if event.text_area.id != "repl-input":
            return
        event.stop()
        code = event.value
        event.text_area.load_text("")
        if code.strip():
            self.run_worker(self.execute_command(code))

    def on_key(self, event: events.Key) -> None:
        focused = self.app.focused if self.app is not None else None
        in_input = isinstance(focused, TextArea) and focused.id == "repl-input"

        if event.key == "ctrl+l":
            self.clear_log()
            event.prevent_default()
            event.stop()
            return

        if in_input:
            if event.key == "escape":
                self.focus()
                event.prevent_default()
                event.stop()
                return
            if event.key == "up" and focused.cursor_location[0] == 0:
                self._history_step(-1, focused)
                event.prevent_default()
                event.stop()
                return
            if event.key == "down" and focused.cursor_location[0] >= focused.document.line_count - 1:
                self._history_step(1, focused)
                event.prevent_default()
                event.stop()
                return
            return

        # Command mode inside REPL view (focus is on ReplView, not on TextArea)
        if event.key in ("enter", "i"):
            self.focus_input()
            event.prevent_default()
            event.stop()

    def _history_step(self, delta: int, inp: TextArea) -> None:
        if not self._history:
            return
        if self._history_index is None:
            if delta > 0:
                return
            self._draft = inp.text
            self._history_index = len(self._history) - 1
        else:
            next_idx = self._history_index + delta
            if next_idx < 0:
                next_idx = 0
            elif next_idx >= len(self._history):
                self._history_index = None
                inp.load_text(self._draft)
                inp.move_cursor(inp.document.end)
                return
            self._history_index = next_idx
        inp.load_text(self._history[self._history_index])
        inp.move_cursor(inp.document.end)
