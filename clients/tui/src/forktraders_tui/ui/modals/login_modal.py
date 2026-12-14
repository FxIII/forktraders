"""LoginModal supporting Direct AgentToken auth or AccountToken agent registration."""

from __future__ import annotations

from collections.abc import Callable

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, Select, Static

from forktraders_tui.client import ApiError, SpaceTradersClient
from forktraders_tui.config import DEFAULT_BASE_URL, TuiProfile

_FACTIONS: tuple[tuple[str, str], ...] = (
    ("COSMIC — Cosmic Engineers", "COSMIC"),
    ("VOID — Voidfarers", "VOID"),
    ("GALACTIC — Galactic Alliance", "GALACTIC"),
    ("QUANTUM — Quantum Federation", "QUANTUM"),
    ("DOMINION — Stellar Dominion", "DOMINION"),
    ("ASTRO — Astro-Belt Syndicate", "ASTRO"),
    ("CORSAIRS — Corsairs", "CORSAIRS"),
    ("OBSIDIAN — Obsidian Syndicate", "OBSIDIAN"),
    ("AEGIS — Aegis Collective", "AEGIS"),
    ("UNITED — United Independent", "UNITED"),
    ("SOLITARY — Solitary", "SOLITARY"),
    ("COBALT — Cobalt Syndicate", "COBALT"),
    ("OMEGA — Omega", "OMEGA"),
    ("ECHO — Echo", "ECHO"),
    ("LORDS — Lords of the Void", "LORDS"),
    ("CULT — Cult of the Void", "CULT"),
    ("ANCIENTS — Ancients", "ANCIENTS"),
    ("SHADOW — Shadow", "SHADOW"),
    ("ETHEREAL — Ethereal", "ETHEREAL"),
)


class LoginModal(ModalScreen[TuiProfile | None]):
    """Modal dialog for configuring Server URL + Agent Token or registering a new Agent."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
    ]

    def __init__(
        self,
        initial_profile: TuiProfile | None = None,
        *,
        client_factory: Callable[[str], SpaceTradersClient] | None = None,
    ) -> None:
        super().__init__()
        self._initial = initial_profile or TuiProfile()
        self._client_factory = client_factory
        self._mode: str = "direct"

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-dialog"):
            yield Static("UPLINK AUTHENTICATION // LOGIN", classes="modal-title")
            with Horizontal(id="login-mode-bar"):
                yield Button(
                    "[1] Direct Agent Token",
                    id="btn-mode-direct",
                    classes="-active-mode",
                )
                yield Button(
                    "[2] Register New Agent",
                    id="btn-mode-register",
                )

            yield Label("Profile Name", classes="modal-label")
            yield Input(
                value=self._initial.name or "default",
                placeholder="default / official / vps",
                id="login-profile-name",
            )

            yield Label("Server URL", classes="modal-label")
            yield Input(
                value=self._initial.base_url or DEFAULT_BASE_URL,
                placeholder="http://localhost:8080",
                id="login-url",
            )

            with Vertical(id="direct-fields"):
                yield Label("Agent Bearer Token", classes="modal-label")
                yield Input(
                    value=self._initial.token,
                    placeholder="Paste SpaceTraders Agent JWT...",
                    password=True,
                    id="login-agent-token",
                )
                yield Label("Agent Symbol (optional)", classes="modal-label")
                yield Input(
                    value=self._initial.agent_symbol,
                    placeholder="Auto-detected on connect",
                    id="login-agent-symbol-opt",
                )

            with Vertical(id="register-fields"):
                yield Label("Account Token (for POST /v2/register)", classes="modal-label")
                yield Input(
                    placeholder="Paste Account Token...",
                    password=True,
                    id="login-account-token",
                )
                yield Label("New Agent Callsign (3-14 chars)", classes="modal-label")
                yield Input(
                    placeholder="e.g. CALLSIGN",
                    id="login-reg-symbol",
                )
                yield Label("Starting Faction", classes="modal-label")
                yield Select(
                    _FACTIONS,
                    value="COSMIC",
                    allow_blank=False,
                    id="login-reg-faction",
                )

            yield Static("", id="login-error", classes="modal-error")

            with Horizontal(classes="modal-actions"):
                yield Button("Cancel", id="btn-login-cancel")
                yield Button("Connect", id="btn-login-submit", classes="-primary")

    def on_mount(self) -> None:
        self._set_mode("direct")
        if self._initial.token:
            self.query_one("#login-agent-token", Input).focus()
        else:
            self.query_one("#login-url", Input).focus()

    def _set_mode(self, mode: str) -> None:
        self._mode = mode
        is_direct = mode == "direct"
        self.query_one("#direct-fields", Vertical).display = is_direct
        self.query_one("#register-fields", Vertical).display = not is_direct
        self.query_one("#btn-mode-direct", Button).set_class(is_direct, "-active-mode")
        self.query_one("#btn-mode-register", Button).set_class(not is_direct, "-active-mode")
        self.query_one("#btn-login-submit", Button).label = (
            "Connect" if is_direct else "Register & Connect"
        )
        self._set_error("")

    def _set_error(self, message: str) -> None:
        self.query_one("#login-error", Static).update(message)

    def action_cancel(self) -> None:
        self.dismiss(None)

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id
        if btn_id == "btn-mode-direct":
            self._set_mode("direct")
        elif btn_id == "btn-mode-register":
            self._set_mode("register")
        elif btn_id == "btn-login-cancel":
            self.dismiss(None)
        elif btn_id == "btn-login-submit":
            await self._submit()

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        await self._submit()

    async def _submit(self) -> None:
        profile_name = (
            self.query_one("#login-profile-name", Input).value.strip() or "default"
        )
        base_url = self.query_one("#login-url", Input).value.strip().rstrip("/")
        if not base_url:
            self._set_error("Server URL is required.")
            return

        if self._mode == "direct":
            token = self.query_one("#login-agent-token", Input).value.strip()
            if not token:
                self._set_error("Agent Token is required.")
                return
            agent_symbol = self.query_one("#login-agent-symbol-opt", Input).value.strip().upper()
            self.dismiss(
                TuiProfile(
                    base_url=base_url,
                    token=token,
                    agent_symbol=agent_symbol,
                    name=profile_name,
                )
            )
            return

        # Register mode
        account_token = self.query_one("#login-account-token", Input).value.strip()
        symbol = self.query_one("#login-reg-symbol", Input).value.strip().upper()
        faction_val = self.query_one("#login-reg-faction", Select).value
        faction = str(faction_val) if isinstance(faction_val, str) and faction_val else "COSMIC"

        if not account_token:
            self._set_error("Account Token is required for registration.")
            return
        if not symbol:
            self._set_error("Agent Callsign is required.")
            return

        submit_btn = self.query_one("#btn-login-submit", Button)
        submit_btn.disabled = True
        self._set_error("")
        try:
            client = (
                self._client_factory(base_url)
                if self._client_factory is not None
                else SpaceTradersClient(base_url=base_url)
            )
            async with client:
                data = await client.register_agent(
                    symbol,
                    faction,
                    account_token=account_token,
                )
        except ApiError as exc:
            self._set_error(f"Registration failed: {exc}")
            submit_btn.disabled = False
            return
        except Exception as exc:
            self._set_error(f"Registration failed: {exc}")
            submit_btn.disabled = False
            return

        token = str(data.get("token") or "").strip() if isinstance(data, dict) else ""
        registered_symbol = symbol
        if isinstance(data, dict) and isinstance(data.get("agent"), dict):
            raw_sym = data["agent"].get("symbol")
            if isinstance(raw_sym, str) and raw_sym.strip():
                registered_symbol = raw_sym.strip()

        if not token:
            self._set_error("Server did not return an agent token.")
            submit_btn.disabled = False
            return

        self.dismiss(
            TuiProfile(
                base_url=base_url,
                token=token,
                agent_symbol=registered_symbol,
                name=profile_name,
            )
        )
