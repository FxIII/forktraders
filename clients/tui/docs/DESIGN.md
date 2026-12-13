# ForkTraders TUI — Documento di Design

Client terminale (**TUI**) in stile **lo-fi sci-fi CRT telemetry deck** per server compatibili con **SpaceTraders API v2.3.0** (e `forktraders.io`).

---

## 1. Posizionamento nel Monorepo (`uv` workspace)

- **Relazione con il server**: fratello indipendente (`clients/tui/`), dichiarato in `[tool.uv.workspace] members = ["clients/tui"]` nel `pyproject.toml` root.
- **Zero accoppiamento**: `forktraders_tui` **non importa mai** `forktraders.*`. Comunica esclusivamente via HTTP REST (`httpx`) e Socket.IO (`python-socketio`) verso `/v2/*`.
- **Dipendenze proprie** (`clients/tui/pyproject.toml`):
  - `textual>=1.0.0`
  - `httpx>=0.28.0`
  - `python-socketio[asyncio_client]>=5.12.0`
- **Entrypoint**: `uv run forktraders-tui`.

---

## 2. Struttura delle Cartelle

```text
clients/tui/
├── pyproject.toml
├── docs/
│   └── DESIGN.md
├── src/
│   └── forktraders_tui/
│       ├── __init__.py
│       ├── app.py                  # ForkTradersTuiApp (Textual App, TCSS, keybindings, tick 1s)
│       ├── config.py               # ProfileStore (~/.config/forktraders-tui/profile.json + env FT_*)
│       ├── client.py               # SpaceTradersClient (httpx) + SocketIOClient (/v2/my/socket.io)
│       ├── events.py               # EventBus async + dataclass eventi interni (ShipArrived, ...)
│       ├── store.py                # StateStore reattivo (agent, ships, waypoints, markets, contracts)
│       ├── procedures/
│       │   ├── __init__.py
│       │   ├── protocol.py         # ShipProcedure Protocol + ProcedureContext + ProcedureRunner
│       │   └── loader.py           # Caricamento dinamico script .py utente (importlib)
│       └── ui/
│           ├── __init__.py
│           ├── theme.tcss          # Tema CRT fosforo verde / ambra / ciano su grafite
│           ├── widgets/
│           │   ├── __init__.py
│           │   ├── header_bar.py   # Agent, Credits, System, Socket.IO status
│           │   ├── fleet_roster.py # Lista navi sinistra (selezione, ETA, cooldown, badge AUTO/MAN)
│           │   ├── sector_radar.py # Mappa ASCII 2D (x, y) + tabella waypoint selezionabile
│           │   ├── ship_bridge.py  # Telemetria nave + barra comandi contestuali + stato procedura
│           │   ├── market_view.py  # Cargo nave + listino mercato live
│           │   ├── contract_view.py# Contratti agente + stato Construction (JumpGate)
│           │   ├── shipyard_view.py# Navi in vendita, repair/scrap, moduli/mount
│           │   └── comms_log.py    # Log live API, Socket.IO ed eventi procedure
│           └── modals/
│               ├── __init__.py
│               ├── login_modal.py      # URL + AgentToken (o AccountToken -> POST /v2/register)
│               ├── flight_mode_modal.py# Scelta DRIFT / STEALTH / CRUISE / BURN
│               ├── amount_modal.py     # Input quantità (Buy, Sell, Deliver, Supply, Transfer, Jettison)
│               ├── jump_warp_modal.py  # Scelta destinazione Warp / Jump
│               └── procedure_modal.py  # [A] Attach / Detach macchina a stati .py su nave
└── tests/
    ├── __init__.py
    ├── test_store_and_events.py    # StateStore, tick 1s, refresh automatico e EventBus
    ├── test_procedure_runner.py    # ShipProcedure attach/detach, routing eventi per nave, pause/stop
    └── test_tui_pilot.py           # Test Textual async (App.run_test) con SpaceTradersClient mockato
```

---

## 3. Estetica & UX ("CRT Telemetry Deck")

### 3.1 Palette TCSS
- **Sfondo principale**: `#090d0c` (nero/grafite CRT)
- **Pannelli / card**: `#0f1714` con bordi `#1f3b2f` (verde scuro) e focus `#39ff9c`
- **Testo primario / nominale**: `#39ff9c` (fosforo verde)
- **Warning / `IN_TRANSIT` / `COOLDOWN`**: `#ffb000` (ambra retro)
- **Radar / coordinate / link**: `#40e0d0` (ciano)
- **Errori / usura critica**: `#ff4d4d` (rosso)

### 3.2 Layout Master–Detail fisso
1. **Header bar (1 riga)**: `FORKTRADERS // CRT-DECK` · `AGENT` · `CREDITS` · `HQ/SYS` · `SIO ● LIVE / ○ OFFLINE`.
2. **Tab bar (1 riga)**: `[1] OPS & RADAR` · `[2] MARKET & CARGO` · `[3] CONTRACTS` · `[4] SHIPYARD & FIT`.
3. **Colonna sinistra (`FleetRoster`, ~26 col)**: sempre visibile; `↑`/`↓` seleziona la nave attiva; mostra simbolo, stato (`ORBIT`/`DOCK`/`TRANSIT`), waypoint, barra `ETA` o `CD` live, fuel/cargo e badge `[MAN]` o `[AUTO]`.
4. **Pannello destro (contestuale alla nave selezionata)**:
   - **`[1] OPS & RADAR`**:
     - Telemetria nave (`status`, `waypoint`, `MODE`, `FUEL`, `CARGO`, `F/R/E condition`, `CDWN`, `AUTO: [MANUAL | script]`).
     - Split `SectorRadar` (mappa ASCII 2D delle coordinate `(x, y)` con icone per tipo waypoint e posizione navi) + tabella `Waypoints` (evidenziando un waypoint si evidenzia sul radar).
     - Plancia comandi contestuali: `[O] Orbit`, `[D] Dock`, `[N] Nav -> <wp>`, `[M] Mode`, `[E] Extract`, `[S] Survey`, `[P] Siphon`, `[R] Refuel`, `[C] Chart`, `[X] Scan`, `[W] Warp`, `[J] Jump`, `[A] Procedure`. I comandi non validi nello stato corrente sono disabilitati visivamente.
   - **`[2] MARKET & CARGO`**:
     - Cargo della nave (`[T] Transfer`, `[J] Jettison`) + listino mercato del waypoint corrente (`[B] Buy`, `[V] Sell` — con nota esplicita se nessuna nave è presente al waypoint).
   - **`[3] CONTRACTS & CONSTRUCTION`**:
     - Contratti dell'agente (`[G] Negotiate`, `[A]ccept`, `[D]eliver` dalla nave selezionata, `[F]ulfill`) + stato `Construction` se il waypoint è un `JUMP_GATE` (`[U] Supply`).
   - **`[4] SHIPYARD & OUTFIT`**:
     - Navi in vendita (`[B] Buy Ship`), preventivi e azioni `Repair` / `Scrap`, lista `Modules` & `Mounts` installati.
5. **Bottom (`CommsLog`, ~6 righe)**: stream cronologico di risposte API, eventi Socket.IO (`systems.{sys}.departure`), `ShipConditionEvent` ed eventi delle procedure.

---

## 4. Architettura Interna & Flusso Dati

### 4.1 Disaccoppiamento `UI` ↔ `Store` ↔ `Client`
- **`SpaceTradersClient` (`client.py`)**: unico punto che parla HTTP (`httpx.AsyncClient` con `Authorization: Bearer <token>`) e gestisce gli errori SpaceTraders (`{"error": {"message", "code", "data"}}` → `ApiError`).
- **`SocketIOClient` (`client.py`)**: `socketio.AsyncClient` connesso a `/v2/my/socket.io`; si iscrive automaticamente ai `systemSymbol` presenti nelle navi della flotta (`{"action": "subscribe", "systemSymbol": ...}`) e pubblica `SocketDeparture` sull'`EventBus`.
- **`StateStore` (`store.py`)**:
  - Unica fonte di verità in memoria per la UI e le procedure.
  - **Tick loop globale (1s)**: scorre i countdown (`arrival`, `cooldown.expiration`) per **tutte** le navi (non solo quella selezionata). Quando una nave raggiunge `arrival <= now` o `cooldown == 0`, esegue il refresh asincrono (`GET /v2/my/ships/{symbol}`) ed emette `ShipArrived` / `CooldownReady` sull'`EventBus`.

### 4.2 Integrazione Macchine a Stati per Nave (`procedures/`)
La plancia è diretta per i comandi manuali, ma prevede il comando **`[A]` (Attach / Detach Procedure)** per collegare uno script `.py` a una nave:

```python
@runtime_checkable
class ShipProcedure(Protocol):
    name: str
    @property
    def state_label(self) -> str: ...

    async def on_start(self, ctx: ProcedureContext) -> None: ...
    async def on_event(self, event: TuiEvent, ctx: ProcedureContext) -> None: ...
    async def on_stop(self, ctx: ProcedureContext) -> None: ...
```

- **`ProcedureContext`**: espone alla procedura solo la vista della propria nave (`ctx.ship`, `ctx.agent`, `ctx.waypoints`), i comandi tipizzati verso `SpaceTradersClient` (`ctx.orbit()`, `ctx.dock()`, `ctx.navigate(wp)`, `ctx.extract()`, `ctx.sell(...)`, `ctx.refuel()`, ...) e `ctx.log(msg)`.
- **`ProcedureRunner`**:
  - Mantiene al massimo una `ShipProcedure` attiva per `shipSymbol` (con coda eventi `asyncio.Queue` dedicata per evitare race condition).
  - Instrada gli eventi (`ShipArrived`, `CooldownReady`, `ShipUpdated`, `ApiErrorEvent`) solo alla procedura della nave interessata.
  - **Sicurezza anti-conflitto**: se l'operatore preme un comando manuale sulla nave (o `[K]` Detach), la procedura viene messa in pausa / scollegata prima di eseguire il comando manuale.

---

## 5. Piano Incrementale di Implementazione (T0–T4)

| Step | Scope | Verifica |
|---|---|---|
| **T0 — Workspace & Base** | `uv` workspace + `clients/tui/pyproject.toml` + `config.py` + `events.py` + `client.py` (`httpx` + Socket.IO) | `uv sync` + unit test su `ProfileStore`, `EventBus` e `SpaceTradersClient` con `httpx.MockTransport` |
| **T1 — `StateStore` & `ProcedureRunner`** | `store.py` (stato flotta, tick globale 1s, refresh automatico) + `procedures/{protocol,loader}.py` | Test async con clock simulato su `ShipArrived` / `CooldownReady` e attach/detach procedura `.py` |
| **T2 — Shell CRT, Login & `[1] OPS & RADAR`** | `theme.tcss`, `app.py`, `HeaderBar`, `FleetRoster`, `SectorRadar`, `ShipBridge`, `CommsLog`, `LoginModal`, `FlightModeModal` | `App.run_test()` su navigazione, selezione nave/waypoint, comandi `orbit`/`dock`/`navigate`/`extract` |
| **T3 — Viste `[2] Market`, `[3] Contracts`, `[4] Shipyard` & `[A] ProcedureModal`** | `MarketView`, `ContractView`, `ShipyardView`, `AmountModal`, `JumpWarpModal`, `ProcedureModal` | `App.run_test()` completo su compra/vendita, contratti, cantiere e attach/detach script `.py` |
| **T4 — Rifinitura Live contro Server Locale** | Verifica end-to-end contro `uvicorn` + SurrealDB Docker, fix layout/scroll/keymap | Giro completo interattivo su `http://localhost:8080` |
