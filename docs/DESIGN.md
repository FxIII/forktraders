# Architettura Backend — ForkTraders (SpaceTraders API v2.3.0)

Documento di progettazione architetturale per un server backend compatibile con **SpaceTraders API v2.3.0** (`openapi: 3.0.1`, `60` path, `64` operazioni: `31 GET`, `32 POST`, `1 PATCH`; `78` schema nominati in `components.schemas`; base path `/v2`, WebSocket/Socket.IO su `/v2/my/socket.io`).

Stack di riferimento:
- **Runtime & Web**: Python 3.14 (`uv`), FastAPI, Pydantic v2, `python-socketio`
- **Database**: SurrealDB (`AsyncSurreal`) — istanza server dedicata via Docker Compose (`compose.yaml`) in dev/prod, motore in-memory `mem://` nei test `pytest`

---

## 1. Principio Architetturale Fondamentale: Due Nature Separate

Analizzando la specifica SpaceTraders v2.3.0 emergono due categorie nette di responsabilità:

1. **Natura 1 — Comportamento standard e codificato dal protocollo (`Core Backend`)**:
   Tutto ciò che la specifica OpenAPI definisce e garantisce al client: routing HTTP (`/v2/*`) e Socket.IO (`/v2/my/socket.io`), autenticazione JWT (`AccountToken` vs `AgentToken`), rate limiting, validazione strict input/output Pydantic v2 (`schemas/`), envelope `{data}` / `{data, meta}` (e le eccezioni codificate `GET /v2/` e `GET /v2/error-codes`), catalogo errori, state machine della nave (`DOCKED` ↔ `IN_ORBIT` → `IN_TRANSIT`), precondizioni delle azioni, visibilità condizionale (*fog-of-war* su `UNCHARTED`, accesso sistemi, presenza nave al mercato/cantiere e visibilità lazy), firma crittografica HMAC-SHA256 dei `Survey`, atomicità su crediti/cargo/mercato/contratti/costruzioni, proiezione dei DTO (`Scanned*`) e *lazy reconciliation*.
   - **Astrazione adottata**: architettura classica a layer `api -> services -> db/repositories` su transazioni SurrealQL single-roundtrip + OCC, senza astrazioni speculative.

2. **Natura 2 — Comportamento non codificato dall'API (`Simulation / World`)**:
   I punti precisi in cui il protocollo specifica *che cosa* succede ma lascia libero *come* il mondo di gioco calcola il risultato: generazione iniziale dell'universo al reset, dotazione iniziale di un nuovo agente, tempi/consumo carburante di navigazione/warp e cooldown jump, raggio scanner/rilevamento stealth/ricompensa chart, rese e degrado di estrazione/siphon/survey/raffinazione, dinamiche di prezzo e supply/activity di mercati e shipyard, preventivi di riparazione/scrap, generazione contratti e variazione reputazione.
   - **Astrazione adottata**: **8 interfacce `Protocol` pure di dominio** (`async def` + `@runtime_checkable` in `domain/simulation.py`) che esprimono esclusivamente *la domanda e la risposta attesa nei termini del dominio SpaceTraders*, senza esporre nelle firme parametri di formule (`basePrice`, moltiplicatori, tick, probabilità) né contenitori opachi (`sim_state: dict`).

```text
+-----------------------------------------------------------------------+
|                       Transport Layer (api/)                          |
|  FastAPI (/v2/*, 64 ops)  |  Auth & RateLimit  |  Socket.IO (/v2/my)  |
+-----------------------------------+-----------------------------------+
                                    |
                                    v
+-----------------------------------------------------------------------+
|                    Application Layer (services/)                      |
|  Precondizioni API, State Machine, Lazy Reconciliation, Survey HMAC,  |
|  Fog-of-War & Proiezioni DTO (Scanned*), Transazioni OCC, Error Map   |
+-------------------+-----------------------------------+---------------+
                    | usa solo Protocol + Schemas       | legge/scrive
                    v                                   v
+-----------------------------------+   +-------------------------------+
|    Contract & Domain Boundary     |   |     Persistence Layer (db/)   |
|  schemas/: 78 Modelli OpenAPI     |   |  AsyncSurreal Repositories    |
|  domain/errors.py: ErrorCode      |   |  SurrealQL Transactions + OCC |
|  domain/simulation.py: 8 Protocol |   |  Graph RELATE & Indici        |
+-------------------+---------------+   +---------------+---------------+
                    ^                                   ^
                    | implementa                        | (opzionale per
+-------------------+---------------+                   |  sim stateful via
|      Simulation Layer (sim/)      |-------------------+  SimulationContext)
|  SimulationRegistry & Bundle      |
|  sim/default/ (parametrizzata e   |
|  sostituibile per intero/modulo)  |
+-----------------------------------+
```

### Regole di Dipendenza tra Layer

- `schemas/` dipende solo da Pydantic v2 e dalla stdlib Python; non importa `fastapi`, `surrealdb`, `services/`, `db/` né `sim/`.
- `domain/` (`errors.py`, `simulation.py`) dipende solo da `schemas/` e dalla stdlib Python (`typing`, `dataclasses`, `enum`, `datetime`); non importa `fastapi`, `surrealdb`, `db/`, `services/` né `sim/`.
- `db/` dipende da `AsyncSurreal`, `schemas/` e `domain/errors.py`; non conosce `FastAPI` né `sim/`.
- `services/` dipende solo da `schemas/`, `domain/` (`AppError`, `ErrorCode`, gli 8 `Protocol` e Value Object) e `db/repositories/`; non importa nulla da `sim/default/` né da implementazioni concrete.
- `api/` dipende da `schemas/`, `domain/errors.py`, `services/` e `config.py`; non accede direttamente a `db/` o `sim/`.
- `sim/` dipende da `schemas/` e `domain/simulation.py` (e riceve `SimulationContext(db: AsyncSurreal)` in fase di costruzione per eventuali implementazioni stateful con tabelle ausiliarie proprie, senza alterare le firme dei `Protocol`).

---

## 2. Struttura del Progetto

Repository gestito con `uv` (`pyproject.toml`, layout `src/`) su Python 3.14:

```text
forktraders.io/
├── pyproject.toml                  # Python 3.14, uv, fastapi, pydantic>=2, python-socketio, surrealdb, pyjwt
├── compose.yaml                    # Servizi surrealdb + backend API
├── docs/
│   └── DESIGN.md
├── src/
│   └── forktraders/
│       ├── __init__.py
│       ├── main.py                 # Entrypoint ASGI (FastAPI /v2 + Socket.IO /v2/my/socket.io), lifespan
│       ├── config.py               # AppSettings (DB, JWT, RateLimit, sim_profile + 8 override granulari)
│       │
│       ├── schemas/                # I 78 modelli Pydantic v2 & enum OpenAPI v2.3.0 (Natura 1)
│       │   ├── __init__.py
│       │   ├── enums.py            # Tutti gli enum OpenAPI (TradeSymbol, WaypointType, ShipType, ...)
│       │   ├── common.py           # Meta, ErrorResponse, TradeGood, Announcement, ServerLink
│       │   ├── world.py            # System, Waypoint, Faction, Construction, Market, Shipyard, JumpGate
│       │   ├── agent.py            # Account, Agent, PublicAgent, AgentEvent, Contract, ...
│       │   ├── fleet.py            # Ship, ShipNav, ShipCargo, ShipFuel, Cooldown, ShipModule, ShipMount, Survey, Scanned*, ...
│       │   ├── transactions.py     # MarketTransaction, ShipyardTransaction, Chart/Repair/Scrap/ModTx
│       │   └── envelopes.py        # Request body & wrapper: ApiDataResponse[T], PaginatedResponse[T], Status, ErrorCodes
│       │
│       ├── domain/                 # Contratti interni di dominio (indipendenti da HTTP e DB)
│       │   ├── errors.py           # ErrorCode (IntEnum) + AppError
│       │   └── simulation.py       # 8 Protocol (@runtime_checkable, async def) + Value Objects di I/O
│       │
│       ├── sim/                    # Confine Natura 2 (implementazioni intercambiabili)
│       │   ├── registry.py         # SimulationRegistry, SimulationContext(db: AsyncSurreal), SimulationBundle
│       │   └── default/            # Implementazione di default (isolata e sostituibile)
│       │       ├── config.py       # DefaultSimSettings (prefisso ST_SIM_DEFAULT__, tutti i parametri di tuning)
│       │       ├── catalog.py      # Dati canonici (navi, componenti, beni, supply chain)
│       │       ├── universe.py     # DefaultUniverseGenerator
│       │       ├── onboarding.py   # DefaultOnboardingSimulator
│       │       ├── navigation.py   # DefaultNavigationSimulator
│       │       ├── exploration.py  # DefaultExplorationSimulator
│       │       ├── extraction.py   # DefaultExtractionSimulator
│       │       ├── market.py       # DefaultMarketSimulator
│       │       ├── shipyard.py     # DefaultShipyardSimulator
│       │       └── contracts.py    # DefaultContractSimulator
│       │
│       ├── db/                     # Layer SurrealDB (Natura 1)
│       │   ├── client.py           # Factory AsyncSurreal (ws://, http://, mem://)
│       │   ├── schema.surql        # DDL SurrealQL (tabelle, campi, relazioni RELATE, DEFINE INDEX)
│       │   ├── bootstrap.py        # Applicazione schema & caricamento universo al reset
│       │   └── repositories/
│       │       ├── base.py         # Helper transazioni single-roundtrip SurrealQL, OCC retry, RecordID(table, symbol)
│       │       ├── server_repo.py  # server_state:active, supply_chain:active, catalog_item
│       │       ├── account_repo.py
│       │       ├── agent_repo.py
│       │       ├── universe_repo.py # System, Waypoint, JumpGate, Construction, Faction
│       │       ├── market_repo.py
│       │       ├── shipyard_repo.py
│       │       ├── ship_repo.py
│       │       ├── contract_repo.py
│       │       └── survey_repo.py
│       │
│       ├── services/               # Logica applicativa e regole di protocollo (Natura 1)
│       │   ├── auth_service.py     # Verifica/emissione JWT AccountToken e AgentToken (reset_id, reset_date, token_version)
│       │   ├── rate_limiter.py     # Token bucket ASGI dependency/middleware (per IP e per token)
│       │   ├── reconciliation.py   # Lazy reconciliation (arrivi navi, cooldown, mercati/shipyard)
│       │   ├── survey_signer.py    # Firma HMAC-SHA256 e verifica integrità Survey
│       │   ├── status_service.py   # GET /, leaderboards, /error-codes, orchestrazione reset universo
│       │   ├── agent_service.py    # Register (OnboardingSimulator), /my/account, /my/agent*, /my/factions, public agents/factions
│       │   ├── system_service.py   # Systems, Waypoints, Fog-of-war, JumpGate, Construction
│       │   ├── market_service.py   # Market visibility + lazy evolution, /market/supply-chain
│       │   ├── shipyard_service.py # Shipyard visibility + lazy evolution
│       │   ├── contract_service.py # Negotiate, accept, deliver, fulfill + reputazione fazione
│       │   ├── fleet_nav.py        # GET /my/ships*, dock, orbit, navigate, warp, jump, PATCH /nav, cooldown, chart
│       │   ├── fleet_resources.py  # survey, extract, extract/survey, siphon, refine
│       │   ├── fleet_cargo.py      # purchase, sell, refuel (anche fromCargo), jettison, transfer
│       │   ├── fleet_shipyard.py   # purchase-ship, get/post repair, get/post scrap, modules/install|remove, mounts/install|remove
│       │   └── fleet_scan.py       # scan/systems, scan/waypoints, scan/ships (proiezione DTO Scanned* nel backend)
│       │
│       ├── api/                    # Boundary trasporto HTTP & Socket.IO (Natura 1)
│       │   ├── dependencies.py     # Depends: auth (Account/Agent/Optional), servizi, paginazione
│       │   ├── pagination.py       # Query page/limit (1..20) + builder Meta
│       │   ├── exception_handlers.py # AppError / ValidationError -> {"error": {"message", "code", "data"}}
│       │   ├── routes/             # Router FastAPI per tag OpenAPI sotto /v2
│       │   │   ├── global_routes.py# GET /, GET /error-codes
│       │   │   ├── accounts.py     # POST /register, GET /my/account
│       │   │   ├── agents.py       # GET /agents, GET /agents/{agentSymbol}, GET /my/agent, GET /my/agent/events
│       │   │   ├── factions.py     # GET /factions, GET /factions/{factionSymbol}, GET /my/factions
│       │   │   ├── systems.py      # /systems*, /waypoints*, /construction*, /market, /jump-gate, /shipyard
│       │   │   ├── contracts.py    # GET /my/contracts*, accept, deliver, fulfill
│       │   │   ├── fleet.py        # /my/ships* (delega a fleet_nav, fleet_resources, fleet_cargo, fleet_shipyard, fleet_scan, contract_service)
│       │   │   └── data.py         # GET /market/supply-chain
│       │   └── socketio/
│       │       ├── server.py       # AsyncServer python-socketio su /v2/my/socket.io
│       │       └── publisher.py    # Adapter per emettere systems.{systemSymbol}.departure post-commit
│       │
│       └── cli/
│           └── main.py             # Comandi admin: create-account, issue-account-token, reset-universe, revoke-agent-token
│
└── tests/
    ├── conftest.py                 # Fixture AsyncSurreal("mem://"), TestClient ASGI, SimulationBundle deterministico
    ├── unit/
    ├── integration/                # Flussi completi REST + Socket.IO + concorrenza OCC su mem://
    └── contract/                   # Validazione automatica contro /tmp/spacetraders_openapi.json (64 ops, 78 schemas)
```

---

## 3. Comportamenti Standard Codificati dall'API (`Core Backend`)

Questa sezione copre tutto ciò che il backend implementa direttamente per conformità al contratto SpaceTraders v2.3.0, senza delegare al layer di simulazione.

### 3.1 Autenticazione JWT, Revoca e Reset

La specifica definisce due `securitySchemes` Bearer JWT:

- **`AccountToken`**: identifica l'account persistente (`sub = account_id`, `token_type = "account"`, `iat`, `jti`). È richiesto da `POST /v2/register` per creare un agente legato all'account (valida `symbol` `^[a-zA-Z0-9-_]+$` di lunghezza 3–14 normalizzato in maiuscolo, unicità nel reset corrente, fazione con `isRecruiting == true`). Poiché la v2.3.0 non espone endpoint pubblici di registrazione account, gli account e i relativi `AccountToken` vengono creati tramite CLI amministrativa (`cli/main.py`) o endpoint admin separato fuori dal prefisso `/v2`.
- **`AgentToken`**: identifica l'agente in uno specifico reset (`sub = agent_symbol`, `account_id`, `reset_id`, `reset_date`, `token_version`, `token_type = "agent"`, `iat`, `jti`). È restituito da `POST /v2/register` e autorizza tutte le rotte `/my/*` (inclusi `GET /v2/my/account` e `/v2/my/socket.io`), `POST /v2/systems/.../construction/supply` e `GET /v2/market/supply-chain`.
  - Ad ogni richiesta autenticata, `AuthService` verifica firma, scadenza (se presente), `token_type == "agent"`, corrispondenza `claims.reset_id == server_state.reset_id` e `claims.reset_date == server_state.reset_date` (invalidando automaticamente i token di reset precedenti con `401`), nonché `claims.token_version == agent.token_version` per consentire la revoca puntuale del token per singolo agente senza dover resettare l'intero universo.
- **Rotte pubbliche o con auth opzionale & quirk OpenAPI v2.3.0**:
  - `GET /v2/`, `GET /v2/error-codes`, `GET /v2/factions*`, `GET /v2/agents*`, `GET /v2/systems*` (inclusi `waypoints*`, `construction`, `market`, `jump-gate`, `shipyard`) accettano chiamate anonime oppure con `AgentToken` opzionale (necessario per determinare la presenza di una nave o l'esplorazione di un sistema). Se il client invia esplicitamente un token *invalido o scaduto* su un endpoint opzionale, il backend risponde comunque `401` (*fail-fast* su credenziali corrotte).
  - **Quirk noti nella specifica OpenAPI v2.3.0**:
    - `GET /v2/factions/{factionSymbol}` ha `security` omessa nella spec raw: va trattato come **pubblico/opzionale**, coerente con `GET /v2/factions`.
    - `GET /v2/my/factions` ha `security` omessa nella spec raw: va protetto con **`AgentToken` obbligatorio**, coerente con tutti gli endpoint `/my/*`.
    - `GET /v2/market/supply-chain` dichiara `security: [{"AgentToken": []}]`: va protetto con **`AgentToken` obbligatorio**.
    - `GET /v2/my/account` dichiara `security: [{"AgentToken": []}]` (e restituisce `{"data": {"account": {"id", "email", "token"?, "createdAt"}}}` con `email` `nullable: true`): accetta `AgentToken` (e opzionalmente `AccountToken` per comodità amministrativa).

### 3.2 Base URL, Envelope, Paginazione, Catalogo Errori e Rate Limiting

- **Base path**: `/v2` (da `servers[0].url` della specifica OpenAPI v2.3.0).
- **Envelope standard & eccezioni**:
  - Oggetto singolo: `{"data": ...}` (`200 OK` o `201 Created`).
  - Liste paginate: `{"data": [...], "meta": {"total": int, "page": int, "limit": int}}` con query params `page >= 1` (default `1`) e `1 <= limit <= 20` (default `10`).
  - Eccezioni strutturali senza wrapper `data`:
    - `GET /v2/` (`get-status`): restituisce direttamente al top-level `{status, version, resetDate, description, stats, health, leaderboards, serverResets, announcements, links}`.
    - `GET /v2/error-codes` (`get-error-codes`): restituisce direttamente `{"errorCodes": [{"code": int, "name": str}]}`.
- **Codici HTTP speciali**:
  - `204 No Content` (body vuoto) su `GET /v2/my/ships/{shipSymbol}/cooldown` quando il cooldown è assente o scaduto.
  - `201 Created` sulle `19` operazioni `POST` di creazione/transazione (`register`, `construction/supply`, `purchase-ship`, `chart`, `negotiate/contract`, `extract`, `extract/survey`, `scan/systems`, `scan/waypoints`, `scan/ships`, `purchase`, `refine`, `sell`, `siphon`, `survey`, `modules/install`, `modules/remove`, `mounts/install`, `mounts/remove`). Tutte le altre operazioni di successo restituiscono `200 OK`.
- **Errori**: `ErrorCode(IntEnum)` in `domain/errors.py` è l'unica fonte di verità condivisa tra tutti i `raise AppError(...)` dei servizi e `GET /v2/error-codes`. Ogni errore HTTP è serializzato nel formato SpaceTraders `{"error": {"message": str, "code": int, "data": dict | None}}` mappato sugli status `400`, `401`, `403`, `404`, `409`, `422`, `429`.
- **Rate Limiting**: middleware/dependency ASGI (`services/rate_limiter.py`) con token bucket (burst + sustained rate per IP e per token) configurabile da `AppSettings`, con risposta `429` e header `Retry-After` / `X-RateLimit-*`.

### 3.3 Visibilità (*Fog-of-War*), Lazy Arrival e Proiezioni DTO

Il database conserva sempre la verità completa dell'universo; il layer applicativo applica in lettura le regole di visibilità della specifica:

- **Waypoint non cartografato (`chart is None`)**: `GET /v2/systems/{systemSymbol}/waypoints` e `GET /v2/systems/{systemSymbol}/waypoints/{waypointSymbol}` sostituiscono i tratti reali con il solo tratto `UNCHARTED`. Al contrario, `POST /v2/my/ships/{shipSymbol}/scan/waypoints` espone i tratti reali anche sui waypoint uncharted senza alterarli permanentemente su DB.
- **`GET /v2/systems/{systemSymbol}`**: accessibile solo se il sistema contiene almeno un waypoint cartografato (`system.has_charted_waypoint == true`) oppure se l'agente autenticato ha visitato il sistema (`agent->visited_system->system`) o ha una nave fisicamente arrivata nel sistema (inclusa nave `IN_TRANSIT` con `route.arrival <= now`).
- **Presenza nave per Market, Shipyard e Scan Ships (Lazy Visibility)**:
  Le query di presenza su un waypoint `W` (o sistema `S`) considerano già arrivate e presenti le navi che soddisfano:
  `(nav.waypointSymbol == W AND nav.status != 'IN_TRANSIT') OR (nav.status == 'IN_TRANSIT' AND nav.route.destination.symbol == W AND nav.route.arrival <= now)`, senza richiedere una chiamata preliminare a `/my/ships`:
  - **Market (`GET .../market`)**: richiede tratto `MARKETPLACE`. `exports`, `imports`, `exchange` sono sempre visibili; `tradeGoods` e `transactions` sono inclusi **solo** se l'agente autenticato ha almeno una nave presente al waypoint (secondo stato riconciliato/lazy).
  - **Shipyard (`GET .../shipyard`)**: richiede tratto `SHIPYARD`. `shipTypes` e `modificationsFee` sono sempre visibili; `ships` e `transactions` sono inclusi **solo** se l'agente ha almeno una nave presente al waypoint.
  - **`POST .../scan/ships`**: considera come candidate presenti nel sistema anche le navi di altri agenti la cui `nav.status == 'IN_TRANSIT'` abbia `route.destination.systemSymbol == systemSymbol` e `route.arrival <= now`.
- **Proiezione DTO (`Scanned*`) nel backend**: i simulatori (`ExplorationSimulator`) non costruiscono mai DTO di trasporto `ScannedSystem`, `ScannedWaypoint`, `ScannedShip`. `services/fleet_scan.py` interroga `ExplorationSimulator.get_scan_profile(...)` e `is_ship_detected(...)`, calcola le distanze, filtra i record letti dal repository e proietta direttamente i modelli Pydantic `ScannedSystem`, `ScannedWaypoint` e `ScannedShip`.

### 3.4 Macchina a Stati della Nave e Invarianti delle Azioni

```text
                dock() [idempotente]
   +------------------------------------------+
   v                                          |
[DOCKED]                                  [IN_ORBIT] <----+
   |                                          |           |
   +----------------------------------------->+           | lazy arrival
                orbit() [idempotente]         |           | (now >= arrival)
                                              v           |
                     navigate() / warp()  [IN_TRANSIT] ---+
```

Tutte le precondizioni strutturali sono verificate dal backend in `services/`:

- **Navigazione (`fleet_nav.py`)**:
  - `dock` / `orbit`: idempotenti se la nave è già nello stato target; vietate se `IN_TRANSIT`.
  - `navigate`: richiede `IN_ORBIT`, destinazione nello **stesso sistema**, diversa dalla posizione corrente, e `fuel.current >= plan.fuel_consumed`. Non richiede assenza di cooldown reattore. Emette `systems.{systemSymbol}.departure` su Socket.IO post-commit.
  - `warp`: richiede `IN_ORBIT`, modulo `MODULE_WARP_DRIVE_*` installato, destinazione in un **sistema diverso**, carburante sufficiente. Emette evento Socket.IO post-commit.
  - `jump`: richiede `IN_ORBIT`, nessun cooldown attivo, waypoint corrente di tipo `JUMP_GATE` con `isUnderConstruction == false`, destinazione presente in `jump_gate.connections` (e non `isUnderConstruction`), acquisto e consumo di `1` unità di `ANTIMATTER` dal mercato locale (`MarketSimulator.quote_trade`), più cooldown reattore. Emette evento Socket.IO post-commit.
  - `PATCH /v2/my/ships/{shipSymbol}/nav`: aggiorna `flightMode` (`DRIFT`, `STEALTH`, `CRUISE`, `BURN`). Se la nave è `IN_TRANSIT` (previa riconciliazione arrivi), invoca `NavigationSimulator.recalculate_transit(...)` per aggiornare `arrival`, consumo carburante ed eventuali `ShipConditionEvent` / `ComponentWear`.
  - `chart`: nave al waypoint (non `IN_TRANSIT`), `waypoint.chart is None`. Guard atomico per garantire ricompensa una tantum (calcolata via `ExplorationSimulator.evaluate_chart_reward`), aggiornamento `agent.chart_count` e `system.has_charted_waypoint`.
- **Mercato & Cargo (`fleet_cargo.py`)**:
  - `purchase` / `sell`: richiedono `DOCKED` su waypoint con tratto `MARKETPLACE`. Il bene deve essere scambiato nel mercato (`EXPORT`/`EXCHANGE` acquistabili, `IMPORT`/`EXCHANGE` vendibili), `1 <= units <= good.tradeVolume`, spazio cargo sufficiente in acquisto, unità presenti in cargo in vendita, crediti sufficienti in acquisto.
  - `refuel`: richiede `DOCKED`.
    - Se `fromCargo=True`: consuma `FUEL` dal cargo della nave (`1` unità cargo = `100` unità carburante nave, senza superare `fuel.capacity`), **non richiede il tratto `MARKETPLACE`**, e registra comunque una `MarketTransaction` di tipo `PURCHASE` con `pricePerUnit=0` e `totalPrice=0` come previsto dallo schema `200`.
    - Se `fromCargo=False` (default): richiede waypoint con tratto `MARKETPLACE` e `FUEL` scambiato sul mercato; acquista le unità intere di `FUEL` necessarie a riempire il serbatoio fino a `fuel.capacity` (o `units` richiesti in carburante nave, limitati alla capacità residua).
  - `transfer`: entrambe le navi dello stesso agente, stesso `waypointSymbol`, stesso `nav.status` (`DOCKED` o `IN_ORBIT`), unità sufficienti in origine e capacità residua in destinazione.
  - `jettison`: unità sufficienti nel cargo della nave.
- **Shipyard & Modifiche (`fleet_shipyard.py`)**:
  - `purchase-ship`: almeno una nave dell'agente presente (non `IN_TRANSIT`, inclusa lazy arrival) al waypoint con tratto `SHIPYARD`, `shipType` venduto dal cantiere, crediti sufficienti; crea nave `{AGENT_SYMBOL}-{HEX}`, aggiorna `agent.ship_count += 1`. **Quirk OpenAPI `ShipyardTransaction`**: il campo `shipSymbol` è `deprecated: true` ma `required` e rappresenta il **`shipType`** (es. `SHIP_MINING_DRONE`), non il simbolo univoco della nuova nave; il backend valorizza entrambi (`shipSymbol = shipType`, `shipType = shipType`).
  - `repair` / `get-repair` / `scrap` / `get-scrap` / `mounts/*` / `modules/*`: nave `DOCKED` al waypoint con tratto `SHIPYARD`. `scrap` rimuove la nave e decrementa `agent.ship_count`. `modules/*` e `mounts/*` verificano item in `catalog_item` e cargo/nave, `moduleSlots`, `mountingPoints`, capacità reattore (`power`), requisito `crew`, capacità residua in stiva (inclusa riduzione `cargo.capacity` alla rimozione di `MODULE_CARGO_HOLD_*`), e addebitano `modificationsFee` (per slot sui moduli, tariffa piatta per i mount come da specifica OpenAPI).
- **Risorse (`fleet_resources.py`)**:
  - `extract` / `extract/survey`: nave `IN_ORBIT`, nessun cooldown attivo, `cargo.units < cargo.capacity`, waypoint estraibile, mount compatibile (`MOUNT_MINING_LASER_*`). Per `extract/survey`, `SurveySigner` verifica la firma HMAC-SHA256 del payload `Survey`, l'appartenenza al waypoint corrente, la non-scadenza (`now < expiration`) e il residuo atomico `uses_remaining > 0` su DB.
  - `siphon`: nave `IN_ORBIT`, nessun cooldown attivo, `cargo.units < cargo.capacity`, waypoint `GAS_GIANT`, `MOUNT_GAS_SIPHON_*` e `MODULE_GAS_PROCESSOR_I`.
  - `survey`: nave `IN_ORBIT`, nessun cooldown attivo, waypoint estraibile, `MOUNT_SURVEYOR_*`. La `signature` generata da `SurveySigner` include un nonce univoco + HMAC-SHA256 su `(symbol, deposits, expiration, size, nonce)` per impedire manomissioni e collisioni anche nello stesso millisecondo.
  - `refine`: nave non `IN_TRANSIT`, nessun cooldown attivo, modulo raffineria installato compatibile con `produce`, input presente in cargo e capacità residua sufficiente per il bilancio netto.
- **Scan (`fleet_scan.py`)**:
  - `scan/systems`, `scan/waypoints`, `scan/ships`: ammessi quando la nave **non è `IN_TRANSIT`** (quindi sia `IN_ORBIT` sia `DOCKED`), nessun cooldown attivo, presenza `MOUNT_SENSOR_ARRAY_*`.
- **Contratti & Costruzioni (`contract_service.py`, `system_service.py`)**:
  - `negotiate/contract`: nave non `IN_TRANSIT` presso waypoint con `faction is not None`; al massimo `1` contratto attivo o offerto non completato/non scaduto per agente.
  - `accept` (`not accepted`, `not fulfilled`, `now <= deadlineToAccept`), `deliver` (nave al `destinationSymbol` non `IN_TRANSIT`, `accepted`, `not fulfilled`, `now <= terms.deadline`, bene nei termini e unità `<= remaining`), `fulfill` (`accepted`, `not fulfilled`, tutte le voci consegnate).
  - `construction/supply`: nave non `IN_TRANSIT` al waypoint, `isUnderConstruction == true`, materiale richiesto con `fulfilled < required`, unità in cargo sufficienti; al raggiungimento di tutti i `required`, imposta `construction.is_complete = true`, `waypoint.is_under_construction = false` e rimuove il trait `UNDER_CONSTRUCTION`.

### 3.5 Socket.IO (`/v2/my/socket.io`)

Server ASGI `python-socketio` (`AsyncServer` montato sul path `/v2/my/socket.io` tramite `api/socketio/server.py` e `publisher.py`):
- Handshake autenticato con `AgentToken` (`auth={"token": ...}` o header `Authorization: Bearer ...`), validato rispetto a `reset_id`, `reset_date` e `token_version`.
- Gestione messaggi client di sottoscrizione/disiscrizione nel formato della specifica (`{"action": "subscribe" | "unsubscribe", "systemSymbol": "..."}`) mappati su room Socket.IO `systems.{systemSymbol}`.
- Dopo il commit su SurrealDB di `navigate`, `warp` o `jump`, il servizio pubblica l'evento `systems.{systemSymbol}.departure` sulla room corrispondente.
- `python-socketio` utilizza il manager in-memory di `AsyncServer` (singolo processo ASGI e test).

---

## 4. Modello Dati SurrealDB (`AsyncSurreal`)

### 4.1 Strategia di Connessione e Convenzioni sui Record ID

- **Dev / Prod**: container SurrealDB v2 orchestrato via Docker Compose (`compose.yaml`, `ws://surrealdb:8000/rpc`), namespace `forktraders`, database `universe`.
- **Test (`pytest`)**: istanza embedded in-memory `AsyncSurreal("mem://")` inizializzata per test/suite applicando `schema.surql`. Nessun servizio esterno necessario per eseguire test di integrazione e concorrenza.
- **Uso esplicito di `RecordID(table, symbol)`**: i simboli SpaceTraders contengono trattini (`X1-DF55-A1`, `BADGER-1`). In SurrealQL vengono sempre passati tramite `RecordID(table, symbol)` come parametri `$id` nelle query parametrizzate, evitando interpolazione di stringhe e ambiguità sintattiche. Ogni aggregato mutabile include `version: int` per *Optimistic Concurrency Control* (OCC).

### 4.2 Tabelle Documenti

| Tabella | Chiave / Record ID | Campi Principali & Note |
| :--- | :--- | :--- |
| `server_state` | `server_state:active` | `reset_id`, `reset_date`, `next_reset`, `reset_frequency`, `status`, `version`, `description`, `announcements`, `links`, `last_market_update` |
| `supply_chain` | `supply_chain:active` | `export_to_import_map` (`object`) — separata da `server_state:active` |
| `catalog_item` | `catalog_item:<SYMBOL>` | `kind` (`GOOD` \| `MODULE` \| `MOUNT`), `symbol`, `payload` — popolata al reset da `GeneratedUniverse` per `refine` e `modules`/`mounts/install` |
| `account` | `account:<ulid>` | `email` (`option<string>`), `token_jti`, `created_at` (sopravvive ai reset) |
| `agent` | `agent:<SYMBOL>` | `account` (`record<account>`), `symbol`, `headquarters`, `credits` (`int`), `starting_faction`, `ship_count` (`int`), `chart_count` (`int`), `token_version` (`int`), `reset_id`, `created_at`, `version` (`int`) |
| `agent_event` | `agent_event:<ulid>` | `agent` (`record<agent>`), `type`, `message`, `data`, `created_at` |
| `faction` | `faction:<SYMBOL>` | `symbol`, `name`, `description`, `headquarters`, `traits`, `is_recruiting` |
| `system` | `system:<SYMBOL>` | `symbol`, `sector_symbol`, `constellation`, `name`, `type`, `x`, `y`, `factions`, `has_charted_waypoint` (`bool`) |
| `waypoint` | `waypoint:<SYMBOL>` | `symbol`, `system` (`record<system>`), `system_symbol`, `type`, `x`, `y`, `orbits`, `orbitals`, `faction`, `traits` (**sempre i tratti reali**), `modifiers`, `chart` (`option<object>`), `is_under_construction` (`bool`), `version` (`int`) |
| `construction` | `construction:<WAYPOINT>` | `waypoint` (`record<waypoint>`), `symbol`, `materials`, `is_complete` (`bool`), `version` (`int`) |
| `market` | `market:<WAYPOINT>` | `waypoint` (`record<waypoint>`), `symbol`, `system_symbol`, `exports`, `imports`, `exchange`, `trade_goods` (`array<object>`), `last_updated_at` (`datetime`), `version` (`int`) |
| `shipyard` | `shipyard:<WAYPOINT>` | `waypoint` (`record<waypoint>`), `symbol`, `system_symbol`, `ship_types`, `ships`, `modifications_fee` (`int`), `last_updated_at` (`datetime`), `version` (`int`) |
| `ship` | `ship:<SYMBOL>` | `symbol`, `agent` (`record<agent>`), `registration`, `nav` (`status`, `systemSymbol`, `waypointSymbol`, `flightMode`, `route`), `crew`, `frame`, `reactor`, `engine`, `modules`, `mounts`, `cargo`, `fuel`, `cooldown` (`totalSeconds`, `expiration`), `version` (`int`) |
| `contract` | `contract:<ulid>` | `agent` (`record<agent>`), `faction_symbol`, `type`, `terms`, `accepted`, `fulfilled`, `expiration`, `deadline_to_accept`, `version` (`int`) |
| `survey` | `survey:<hash>` | `signature`, `waypoint_symbol`, `deposits`, `expiration`, `size`, `max_extractions`, `uses_remaining` (`int`), `version` (`int`) |
| `market_transaction` | `market_transaction:<ulid>` | `waypoint_symbol`, `ship_symbol`, `trade_symbol`, `type`, `units`, `price_per_unit`, `total_price`, `timestamp` |
| `shipyard_transaction` | `shipyard_transaction:<ulid>` | `waypoint_symbol`, `ship_symbol` (= `shipType`), `ship_type`, `price`, `agent_symbol`, `timestamp` |
| `ship_ledger_event` | `ship_ledger_event:<ulid>` | Storico unificato (`kind`: `CHART` \| `REPAIR` \| `SCRAP` \| `MODIFICATION`), `waypoint_symbol`, `ship_symbol`, `trade_symbol`, `total_price`, `timestamp` |

### 4.3 Relazioni Grafo (`RELATE`)

Si usa `RELATE` dove la semantica a grafo offre traversal naturali e attributi d'arco, evitando duplicazioni inutili su relazioni `1:N` gerarchiche come `ship.agent` o `waypoint.system`:

1. **`waypoint->jump_connected->waypoint`**
   Topologia della rete dei Jump Gate (`RELATE $gate_a->jump_connected->$gate_b`):
   - `GET .../jump-gate`: `SELECT VALUE ->jump_connected->waypoint.symbol FROM $gate_id`.
   - `POST .../jump`: verifica diretta della connessione in transazione (`SELECT VALUE id FROM $origin_gate_id->jump_connected WHERE out = $dest_gate_id`) senza caricare l'intero grafo.
2. **`agent->faction_reputation->faction`** (campi arco: `reputation: int`, `updated_at: datetime`)
   - `GET /v2/my/factions`: paginazione sugli archi in uscita `SELECT out.symbol AS symbol, reputation FROM $agent_id->faction_reputation`.
   - `fulfill-contract`: aggiornamento atomico della reputazione sull'arco esistente (o `RELATE` se assente).
3. **`agent->visited_system->system`** (campo arco: `first_visited_at: datetime`)
   - Registra i sistemi visitati da almeno una nave dell'agente (aggiornato al registration, `warp`, `jump` e lazy arrival), consentendo il controllo $O(1)$ di visibilità in `GET /v2/systems/{systemSymbol}`.

### 4.4 Indici Principali (`schema.surql`)

```surql
DEFINE INDEX idx_faction_symbol       ON faction            FIELDS symbol UNIQUE;
DEFINE INDEX idx_catalog_item_symbol  ON catalog_item       FIELDS symbol UNIQUE;

DEFINE INDEX idx_agent_symbol         ON agent              FIELDS symbol UNIQUE;
DEFINE INDEX idx_agent_account        ON agent              FIELDS account;
DEFINE INDEX idx_agent_credits        ON agent              FIELDS credits;
DEFINE INDEX idx_agent_charts         ON agent              FIELDS chart_count;
DEFINE INDEX idx_agent_event_agent_ts ON agent_event        FIELDS agent, created_at;

DEFINE INDEX idx_system_symbol        ON system             FIELDS symbol UNIQUE;
DEFINE INDEX idx_system_coords        ON system             FIELDS x, y;

DEFINE INDEX idx_waypoint_symbol      ON waypoint           FIELDS symbol UNIQUE;
DEFINE INDEX idx_waypoint_system      ON waypoint           FIELDS system_symbol;
DEFINE INDEX idx_waypoint_sys_type    ON waypoint           FIELDS system_symbol, type;

DEFINE INDEX idx_ship_symbol          ON ship               FIELDS symbol UNIQUE;
DEFINE INDEX idx_ship_agent           ON ship               FIELDS agent;
DEFINE INDEX idx_ship_agent_wp        ON ship               FIELDS agent, nav.waypointSymbol, nav.status;
DEFINE INDEX idx_ship_sys_wp          ON ship               FIELDS nav.systemSymbol, nav.waypointSymbol;
DEFINE INDEX idx_ship_transit_arr     ON ship               FIELDS nav.status, nav.route.arrival;

DEFINE INDEX idx_contract_agent       ON contract           FIELDS agent, accepted, fulfilled;
DEFINE INDEX idx_survey_sig           ON survey             FIELDS signature UNIQUE;
DEFINE INDEX idx_survey_exp           ON survey             FIELDS expiration;

DEFINE INDEX idx_market_tx_wp_ts      ON market_transaction   FIELDS waypoint_symbol, timestamp;
DEFINE INDEX idx_shipyard_tx_wp_ts    ON shipyard_transaction FIELDS waypoint_symbol, timestamp;
DEFINE INDEX idx_ship_ledger_wp_ts    ON ship_ledger_event    FIELDS waypoint_symbol, timestamp;
```

*(Nota: `idx_system_coords` accelera la pre-selezione bounding box `[x - r, x + r, y - r, y + r]` in `scan/systems` prima del filtraggio euclideo con `ScanProfile.max_distance`; `idx_ship_transit_arr` e `idx_ship_agent_wp` supportano sia le query di presenza standard sia la visibilità lazy di navi con `route.arrival <= now`.)*

### 4.5 Transazioni, Concorrenza e Anti-Race Condition

In presenza di chiamate concorrenti dello stesso agente (es. 5 navi che eseguono `purchase` o `extract/survey` in parallelo) o di agenti diversi sullo stesso mercato/cantiere/costruzione:

1. **Transazioni single-roundtrip SurrealQL (`BEGIN TRANSACTION ... COMMIT TRANSACTION`)**:
   Tutte le mutazioni multi-record (`agent.credits` + `ship.cargo` + `market.trade_goods` + `market_transaction`, `ship_from` + `ship_to` in `transfer`, `ship` + `survey.uses_remaining`, `ship.cargo` + `construction` + `waypoint`) vengono inviate in un'unica chiamata `db.query(...)` con `RecordID` parametrizzati. Nessuna transazione DB resta aperta durante l'esecuzione della simulazione Python.
2. **Guard condizionali + OCC (`version`)**:
   Ogni `UPDATE` nella transazione verifica sia lo stato atteso sia la versione letta:
   ```surql
   BEGIN TRANSACTION;
   LET $s = UPDATE $ship_id SET cargo = $new_cargo, version += 1
            WHERE version = $ship_ver
              AND nav.status = 'DOCKED'
              AND nav.waypointSymbol = $wp_symbol;
   IF array::len($s) == 0 { THROW "CONFLICT:SHIP"; };

   LET $a = UPDATE $agent_id SET credits -= $total_price, version += 1
            WHERE version = $agent_ver AND credits >= $total_price;
   IF array::len($a) == 0 { THROW "CONFLICT:AGENT"; };

   LET $m = UPDATE $market_id SET trade_goods = $new_goods, last_updated_at = $now, version += 1
            WHERE version = $market_ver;
   IF array::len($m) == 0 { THROW "CONFLICT:MARKET"; };

   CREATE market_transaction CONTENT $tx;
   COMMIT TRANSACTION;
   ```
   Se una sola precondizione fallisce o una richiesta concorrente ha incrementato `version`, SurrealDB annulla l'intera transazione.
3. **Retry controllato vs `409 Conflict`**:
   L'helper `run_occ_transaction(...)` in `db/repositories/base.py` riesegue il ciclo *read → validate → simulate → commit* fino a `3` volte con breve backoff jitterato quando il conflitto deriva da contesa su risorse condivise (`agent.credits`, `market`, `shipyard`, `construction`) e le precondizioni risultano ancora valide alla ri-lettura; se la precondizione non è più soddisfatta (es. fondi esauriti, nave in transito, survey esaurita, waypoint già cartografato), solleva subito l'`AppError` appropriato (`409` / `400`).
4. **Identico comportamento prod / `mem://`**:
   Poiché la sincronizzazione risiede interamente nelle transazioni SurrealQL + OCC (senza lock `asyncio` in-process), i test su `AsyncSurreal("mem://")` esercitano la stessa logica concorrente della produzione multi-worker.

### 4.6 Lazy Reconciliation

Nessun worker di polling per-nave gestisce gli arrivi o la scadenza dei cooldown:

- **Arrivo navi (`IN_TRANSIT` → `IN_ORBIT`)**:
  Ogni operazione di lettura o mutazione su una nave invoca `reconcile_ship_arrival(ship, now)`: se `nav.status == IN_TRANSIT` e `now >= nav.route.arrival`, esegue un `UPDATE` condizionale (`WHERE version = $ver AND nav.status = 'IN_TRANSIT' AND nav.route.arrival <= $now`) portando `nav.status = 'IN_ORBIT'`, aggiornando `nav.waypointSymbol` / `nav.systemSymbol` alla destinazione (preservando `nav.route` come ultimo transito), e creando `RELATE $agent_id->visited_system->$system_id` se mancante.
- **Visibilità lazy su `market`, `shipyard`, `systems/{id}` e `scan/ships`**:
  Le query di presenza *fog-of-war* e prossimità considerano già presenti al waypoint/sistema target anche le navi con `nav.status == 'IN_TRANSIT' AND nav.route.arrival <= $now`, garantendo visibilità immediata senza dover chiamare prima `/my/ships`.
- **Cooldown reattore**:
  Persistito solo come `(totalSeconds, expiration)`. In serializzazione `remainingSeconds = max(0, ceil((expiration - now).total_seconds()))`. Se `remainingSeconds == 0`, il cooldown è considerato terminato (`GET /cooldown` risponde `204 No Content`) senza scritture su DB.
- **Evoluzione mercati / shipyard**:
  Persistiti con `last_updated_at`. Alla lettura o prima di una transazione, se `now - last_updated_at` supera la soglia configurata, `reconciliation.py` invoca `MarketSimulator.evolve_market(..., construction=...)` (o `ShipyardSimulator.evolve_shipyard(...)`) e persiste con guard `WHERE version = $ver AND last_updated_at = $prev_ts`. In aggiunta, un job leggero opzionale nel lifespan può aggiornare periodicamente `server_state:active.last_market_update` (esposto in `GET /v2/` sotto `health.lastMarketUpdate`) e i mercati attivi.

---

## 5. Confini di Simulazione: Gli 8 `Protocol` (`domain/simulation.py`)

Tutte le interfacce rispettano il vincolo stretto di **purezza di dominio**:
- Tutte definite come `async def` su classi `@runtime_checkable` `Protocol`.
- Solo tipi e concetti SpaceTraders in ingresso e in uscita (`Ship`, `Waypoint`, `System`, `Faction`, `Market`, `MarketTradeGood`, `Construction`, `Contract`, `TradeSymbol`, `ShipConditionEvent`, `datetime`).
- **Nessun** parametro legato a formule (`basePrice`, moltiplicatori, tassi di degrado, probabilità, tick), **nessun** `sim_state: dict`, e **nessuna** costruzione di DTO HTTP (`Scanned*`) nei simulatori.
- I `Protocol` non sollevano errori HTTP: restituiscono Value Object di dominio tipizzati; i `services/` applicano le regole API e mappano le violazioni in `ErrorCode`.

### 5.1 Value Objects di Scambio (`domain/simulation.py`)

```python
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Mapping, Protocol, Sequence, runtime_checkable

from forktraders.schemas.enums import (
    ActivityLevel,
    ContractType,
    ShipNavFlightMode,
    ShipRole,
    ShipType,
    SupplyLevel,
    SurveySize,
    TradeSymbol,
    WaypointModifierSymbol,
)
from forktraders.schemas.agent import Agent, Contract, ContractTerms
from forktraders.schemas.common import Announcement, ServerLink, TradeGood
from forktraders.schemas.fleet import (
    Ship,
    ShipCargo,
    ShipConditionEvent,
    ShipModule,
    ShipMount,
    Survey,
)
from forktraders.schemas.transactions import MarketTransaction, ShipyardTransaction
from forktraders.schemas.world import (
    Construction,
    Faction,
    Market,
    MarketTradeGood,
    Shipyard,
    ShipyardShip,
    System,
    Waypoint,
    WaypointModifier,
)

RefineTarget = Literal[
    "IRON", "COPPER", "SILVER", "GOLD", "ALUMINUM",
    "PLATINUM", "URANITE", "MERITIUM", "FUEL",
]
MarketTradeKind = Literal["PURCHASE", "SELL"]
ScanScope = Literal["SYSTEM", "WAYPOINT", "SHIP"]


@dataclass(frozen=True, slots=True)
class ComponentWear:
    frame_condition_delta: float = 0.0
    reactor_condition_delta: float = 0.0
    engine_condition_delta: float = 0.0


@dataclass(frozen=True, slots=True)
class ComponentHealth:
    condition: float
    integrity: float


@dataclass(frozen=True, slots=True)
class TradeAmount:
    trade_symbol: TradeSymbol
    units: int


@dataclass(frozen=True, slots=True)
class TransitEndpoint:
    waypoint: Waypoint
    system: System


@dataclass(frozen=True, slots=True)
class TransitPlan:
    duration_seconds: int
    fuel_consumed: int
    wear: ComponentWear = field(default_factory=ComponentWear)
    events: tuple[ShipConditionEvent, ...] = ()


@dataclass(frozen=True, slots=True)
class TransitAdjustment:
    remaining_seconds: int
    additional_fuel_consumed: int
    wear: ComponentWear = field(default_factory=ComponentWear)
    events: tuple[ShipConditionEvent, ...] = ()


@dataclass(frozen=True, slots=True)
class JumpPlan:
    cooldown_seconds: int
    wear: ComponentWear = field(default_factory=ComponentWear)
    events: tuple[ShipConditionEvent, ...] = ()


@dataclass(frozen=True, slots=True)
class ScanProfile:
    max_distance: int
    cooldown_seconds: int


@dataclass(frozen=True, slots=True)
class SurveyDraft:
    deposits: tuple[TradeSymbol, ...]
    expiration: datetime
    size: SurveySize
    max_extractions: int


@dataclass(frozen=True, slots=True)
class SurveyOutcome:
    surveys: tuple[SurveyDraft, ...]
    cooldown_seconds: int
    wear: ComponentWear = field(default_factory=ComponentWear)
    events: tuple[ShipConditionEvent, ...] = ()


@dataclass(frozen=True, slots=True)
class ExtractionOutcome:
    yield_good: TradeGood
    units: int
    cooldown_seconds: int
    added_modifiers: tuple[WaypointModifier, ...] = ()
    removed_modifiers: tuple[WaypointModifierSymbol, ...] = ()
    wear: ComponentWear = field(default_factory=ComponentWear)
    events: tuple[ShipConditionEvent, ...] = ()


@dataclass(frozen=True, slots=True)
class SiphonOutcome:
    yield_good: TradeGood
    units: int
    cooldown_seconds: int
    wear: ComponentWear = field(default_factory=ComponentWear)
    events: tuple[ShipConditionEvent, ...] = ()


@dataclass(frozen=True, slots=True)
class RefinePlan:
    consumed: tuple[TradeAmount, ...]
    produced: tuple[TradeAmount, ...]
    cooldown_seconds: int
    wear: ComponentWear = field(default_factory=ComponentWear)
    events: tuple[ShipConditionEvent, ...] = ()


@dataclass(frozen=True, slots=True)
class TradeQuote:
    price_per_unit: int
    total_price: int
    updated_good: MarketTradeGood


@dataclass(frozen=True, slots=True)
class ShipPurchaseQuote:
    purchase_price: int
    updated_supply: SupplyLevel
    updated_activity: ActivityLevel | None


@dataclass(frozen=True, slots=True)
class RepairQuote:
    total_price: int
    frame: ComponentHealth
    reactor: ComponentHealth
    engine: ComponentHealth


@dataclass(frozen=True, slots=True)
class ScrapQuote:
    total_price: int


@dataclass(frozen=True, slots=True)
class ContractDraft:
    type: ContractType
    terms: ContractTerms
    deadline_to_accept: datetime


@dataclass(frozen=True, slots=True)
class StartingShipSpec:
    ship_type: ShipType
    role: ShipRole
    template: ShipyardShip


@dataclass(frozen=True, slots=True)
class OnboardingPlan:
    starting_credits: int
    headquarters_waypoint_symbol: str
    starting_ships: tuple[StartingShipSpec, ...]
    initial_contract: ContractDraft | None
    initial_faction_reputation: int = 0


@dataclass(frozen=True, slots=True)
class MarketSeed:
    waypoint_symbol: str
    exports: tuple[TradeGood, ...]
    imports: tuple[TradeGood, ...]
    exchange: tuple[TradeGood, ...]
    trade_goods: tuple[MarketTradeGood, ...]


@dataclass(frozen=True, slots=True)
class ShipyardSeed:
    waypoint_symbol: str
    ship_types: tuple[ShipType, ...]
    ships: tuple[ShipyardShip, ...]
    modifications_fee: int


@dataclass(frozen=True, slots=True)
class GeneratedUniverse:
    factions: tuple[Faction, ...]
    systems: tuple[System, ...]
    waypoints: tuple[Waypoint, ...]
    jump_gate_links: tuple[tuple[str, str], ...]
    constructions: tuple[Construction, ...]
    markets: tuple[MarketSeed, ...]
    shipyards: tuple[ShipyardSeed, ...]
    supply_chain: Mapping[TradeSymbol, tuple[TradeSymbol, ...]]
    ship_templates: Mapping[ShipType, ShipyardShip]
    trade_goods: tuple[TradeGood, ...] = ()
    modules: Mapping[str, ShipModule] = field(default_factory=dict)
    mounts: Mapping[str, ShipMount] = field(default_factory=dict)
    announcements: tuple[Announcement, ...] = ()
    links: tuple[ServerLink, ...] = ()
```

### 5.2 Gli 8 `Protocol` di Simulazione

```python
@runtime_checkable
class UniverseGenerator(Protocol):
    async def generate(self, reset_id: str, now: datetime) -> GeneratedUniverse: ...


@runtime_checkable
class OnboardingSimulator(Protocol):
    async def plan_agent_onboarding(
        self,
        agent_symbol: str,
        faction: Faction,
        faction_waypoints: Sequence[Waypoint],
        ship_templates: Mapping[ShipType, ShipyardShip],
        now: datetime,
    ) -> OnboardingPlan: ...


@runtime_checkable
class NavigationSimulator(Protocol):
    async def plan_navigate(
        self,
        ship: Ship,
        origin: Waypoint,
        destination: Waypoint,
        flight_mode: ShipNavFlightMode,
        now: datetime,
    ) -> TransitPlan: ...

    async def plan_warp(
        self,
        ship: Ship,
        origin: TransitEndpoint,
        destination: TransitEndpoint,
        flight_mode: ShipNavFlightMode,
        now: datetime,
    ) -> TransitPlan: ...

    async def recalculate_transit(
        self,
        ship: Ship,
        origin: TransitEndpoint,
        destination: TransitEndpoint,
        new_flight_mode: ShipNavFlightMode,
        elapsed_seconds: float,
        now: datetime,
    ) -> TransitAdjustment: ...

    async def plan_jump(
        self,
        ship: Ship,
        origin_system: System,
        destination_system: System,
        now: datetime,
    ) -> JumpPlan: ...


@runtime_checkable
class ExplorationSimulator(Protocol):
    async def get_scan_profile(
        self,
        ship: Ship,
        scope: ScanScope,
        now: datetime,
    ) -> ScanProfile: ...

    async def is_ship_detected(
        self,
        scanner: Ship,
        target: Ship,
        distance: float,
        now: datetime,
    ) -> bool: ...

    async def evaluate_chart_reward(
        self,
        ship: Ship,
        waypoint: Waypoint,
        now: datetime,
    ) -> int: ...


@runtime_checkable
class ExtractionSimulator(Protocol):
    async def create_surveys(
        self,
        ship: Ship,
        waypoint: Waypoint,
        now: datetime,
    ) -> SurveyOutcome: ...

    async def extract(
        self,
        ship: Ship,
        waypoint: Waypoint,
        survey: Survey | None,
        available_cargo_space: int,
        now: datetime,
    ) -> ExtractionOutcome: ...

    async def siphon(
        self,
        ship: Ship,
        waypoint: Waypoint,
        available_cargo_space: int,
        now: datetime,
    ) -> SiphonOutcome: ...

    async def plan_refinement(
        self,
        ship: Ship,
        produce: RefineTarget,
        cargo: ShipCargo,
        now: datetime,
    ) -> RefinePlan: ...


@runtime_checkable
class MarketSimulator(Protocol):
    async def quote_trade(
        self,
        waypoint: Waypoint,
        good: MarketTradeGood,
        trade_type: MarketTradeKind,
        units: int,
        now: datetime,
    ) -> TradeQuote: ...

    async def evolve_market(
        self,
        waypoint: Waypoint,
        current_goods: Sequence[MarketTradeGood],
        recent_transactions: Sequence[MarketTransaction],
        construction: Construction | None,
        last_updated_at: datetime,
        now: datetime,
    ) -> list[MarketTradeGood]: ...


@runtime_checkable
class ShipyardSimulator(Protocol):
    async def quote_ship_purchase(
        self,
        waypoint: Waypoint,
        ship_listing: ShipyardShip,
        now: datetime,
    ) -> ShipPurchaseQuote: ...

    async def quote_repair(
        self,
        ship: Ship,
        waypoint: Waypoint,
        shipyard: Shipyard,
        local_market: Market | None,
        now: datetime,
    ) -> RepairQuote: ...

    async def quote_scrap(
        self,
        ship: Ship,
        waypoint: Waypoint,
        shipyard: Shipyard,
        local_market: Market | None,
        now: datetime,
    ) -> ScrapQuote: ...

    async def evolve_shipyard(
        self,
        waypoint: Waypoint,
        current_ships: Sequence[ShipyardShip],
        recent_transactions: Sequence[ShipyardTransaction],
        last_updated_at: datetime,
        now: datetime,
    ) -> list[ShipyardShip]: ...


@runtime_checkable
class ContractSimulator(Protocol):
    async def negotiate_contract(
        self,
        agent: Agent,
        faction: Faction,
        faction_reputation: int,
        ship: Ship,
        system_waypoints: Sequence[Waypoint],
        now: datetime,
    ) -> ContractDraft: ...

    async def evaluate_fulfillment_reputation(
        self,
        agent: Agent,
        contract: Contract,
        current_reputation: int,
        now: datetime,
    ) -> int: ...
```

### 5.3 Cosa Resta Completamente Libero alle Implementazioni

- **`UniverseGenerator`**: numero di sistemi, topologia dei cluster/settori, distribuzione dei `WaypointType` e dei tratti, quali waypoint nascono già cartografati, grafo JumpGate, materiali delle costruzioni, `exportToImportMap`, cataloghi `TradeGood`/`ShipModule`/`ShipMount` e prezzi iniziali.
- **`OnboardingSimulator`**: crediti di partenza (es. `175_000` nel default), selezione del waypoint HQ tra quelli della fazione, flotta iniziale e presenza/struttura del contratto iniziale.
- **`NavigationSimulator`**: formule di distanza/velocità/carburante per `DRIFT`/`CRUISE`/`BURN`/`STEALTH`, impatto di `frame.condition`/`integrity` o `crew.morale`/`rotation`, probabilità e scelta di `ShipConditionEvent` e usura `ComponentWear`, ricalcolo della rotta residua in transito e cooldown del jump.
- **`ExplorationSimulator`**: raggio sensori e cooldown per tipo di scan (`SYSTEM`, `WAYPOINT`, `SHIP`), regole di rilevamento per navi in `STEALTH` o attenuate dalla distanza, scala premi del charting in base alla rarità dei tratti.
- **`ExtractionSimulator`**: probabilità e quantità estratte/sifonate in base ai tratti del waypoint, `SurveyDeposit` multipli, potenza/numero dei mount, usura e comparsa/rimozione di `WaypointModifier` (`STRIPPED`, `UNSTABLE`, ecc.), durata cooldown in funzione del reattore, numero/durata/capacità dei `Survey`, ricette/cooldown di raffinazione.
- **`MarketSimulator`**: curve domanda/offerta, spread acquisto/vendita, transizioni tra `SupplyLevel` (`SCARCE`..`ABUNDANT`) e `ActivityLevel`, reazione temporale o propagazione lungo `exportToImportMap` e impatto delle `Construction` (`construction: Construction | None`).
- **`ShipyardSimulator`**: dinamica prezzi/scorte delle navi, calcolo costi di riparazione (anche in funzione della disponibilità locale di beni come `SHIP_PARTS`/`SHIP_PLATING` tramite `local_market`) e trade-off `condition` vs perdita permanente di `integrity`, valore di scrap.
- **`ContractSimulator`**: scelta di `ContractType`, merci, quantità, scadenze, pagamenti `onAccepted`/`onFulfilled`, e impatto della reputazione di fazione.

**Nota sulle implementazioni custom stateful**: se un'implementazione alternativa necessita di stato proprio non previsto dallo schema SpaceTraders (es. giacimenti finiti per asteroide o economie basate su stock continuo/NPC), lo incapsula internamente (in memoria o in tabelle SurrealDB dedicate tramite `SimulationContext.db`) indicizzato per `waypointSymbol`/`systemSymbol`, senza mai alterare le firme dei `Protocol`.

---

## 6. Configurazione, Registry e CLI di Amministrazione

Il collegamento tra backend e simulazione avviene tramite `SimulationRegistry` e `SimulationBundle` assemblati all'avvio dell'applicazione (`lifespan` di FastAPI).

### 6.1 Separazione tra `AppSettings` e Configurazione del Simulatore

- **`AppSettings`** (`config.py`, prefisso env `ST_`): contiene solo parametri infrastrutturali e di protocollo (URL/credenziali/namespace SurrealDB, segreti JWT e Survey HMAC, durata reset, rate limit) più i selettori dei provider:
  - `sim_profile: str = "default"`
  - override granulari opzionali per ciascuno degli 8 sottosistemi: `sim_universe`, `sim_onboarding`, `sim_navigation`, `sim_exploration`, `sim_extraction`, `sim_market`, `sim_shipyard`, `sim_contracts` (ciascuno accetta un nome registrato come `"default"` oppure un import path `"modulo:factory"`).
- **`DefaultSimSettings`** (`sim/default/config.py`, prefisso env `ST_SIM_DEFAULT__`): modello Pydantic separato letto esclusivamente dalle factory di `sim/default/`. Nessun altro modulo importa `DefaultSimSettings`. Un'eventuale implementazione esterna `sim/my_economy/` definisce la propria classe `*Settings` e la legge dentro la propria factory usando `SimulationContext`.

### 6.2 `SimulationRegistry` e `SimulationBundle`

```python
@dataclass(frozen=True, slots=True)
class SimulationContext:
    db: AsyncSurreal
    env_prefix: str = "ST_SIM_"


@dataclass(frozen=True, slots=True)
class SimulationBundle:
    universe: UniverseGenerator
    onboarding: OnboardingSimulator
    navigation: NavigationSimulator
    exploration: ExplorationSimulator
    extraction: ExtractionSimulator
    market: MarketSimulator
    shipyard: ShipyardSimulator
    contracts: ContractSimulator
```

Flusso di registrazione e binding:
1. Ogni sottosistema accetta factory con firma `Callable[[SimulationContext], TProtocol]`.
2. `SimulationRegistry` registra il preset `"default"` (e qualsiasi profilo alternativo interno o caricato via dotted path `pkg.mod:factory`).
3. All'avvio (`create_app(settings, sim_bundle=None)`):
   - Se `sim_bundle` è passato esplicitamente (caso tipico dei test `pytest` con simulazione deterministica), il backend lo usa direttamente senza interrogare il registry.
   - Altrimenti `SimulationRegistry.build(settings, context)` risolve le 8 factory (profilo base + eventuali override per dominio), istanzia i componenti, verifica a runtime con `isinstance(impl, ExpectedProtocol)` la conformità ai `@runtime_checkable` `Protocol`, e costruisce il `SimulationBundle` immutabile iniettato nei servizi.
4. Sostituire l'intera simulazione o un singolo sottosistema (es. `ST_SIM_MARKET=my_sim:make_orderbook_market` o `ST_SIM_EXPLORATION=my_sim:make_stealth_radar`) richiede **zero modifiche** a `api/`, `services/`, `db/`, `schemas/` o `domain/`.

### 6.3 CLI Operativa (`cli/main.py`)

Poiché SpaceTraders v2.3.0 non espone endpoint pubblici di gestione account o reset galattico, `src/forktraders/cli/main.py` fornisce i comandi amministrativi essenziali:
- `create-account`: crea il record `account` su SurrealDB (email opzionale) ed emette il relativo `AccountToken`.
- `issue-account-token`: rigenera un `AccountToken` per un account esistente.
- `reset-universe`: genera un nuovo `reset_id` / `reset_date`, invoca `UniverseGenerator.generate(...)`, applica il bootstrap atomico delle tabelle (`system`, `waypoint`, `faction`, `jump_connected`, `market`, `shipyard`, `construction`, `supply_chain:active`, `catalog_item`, `server_state:active`) invalidando tutti gli `AgentToken` dei reset precedenti.
- `revoke-agent-token`: incrementa `agent.token_version` su SurrealDB per revocare istantaneamente i token di un singolo agente.

---

## 7. Piano Incrementale a Milestone (M0–M5)

Ogni milestone produce codice eseguibile e coperto da test `pytest` su `AsyncSurreal("mem://")`.

| Milestone | Scope Funzionale & Tecnico | Verifica / Criterio di Uscita |
| :--- | :--- | :--- |
| **M0 — Fondamenta, Schema OpenAPI & Contratti** | Setup `uv` + Python 3.14, `compose.yaml` (SurrealDB), `config.py`, tutti i `78` modelli ed enum in `schemas/`, `ErrorCode`/`AppError` in `domain/errors.py`, gli `8` `Protocol` (`async def` + `@runtime_checkable`) + Value Object in `domain/simulation.py`, `SimulationRegistry` + `SimulationContext`, connessione `AsyncSurreal` (`mem://` e server) + `schema.surql` con `DEFINE INDEX` espliciti e helper `RecordID(table, symbol)`. | Test validazione/serializzazione Pydantic dei `78` schema contro `/tmp/spacetraders_openapi.json`; smoke test `mem://` e verifica runtime `SimulationRegistry`. |
| **M1 — Auth, Universo, Global, Onboarding & CLI** | JWT `AccountToken`/`AgentToken` (con `reset_id`, `reset_date`, `token_version`), `cli/main.py` (`create-account`, `issue-account-token`, `reset-universe`, `revoke-agent-token`), `DefaultUniverseGenerator` + `DefaultOnboardingSimulator` minimali, `GET /v2/`, `GET /v2/error-codes`, `GET /v2/factions*` (pubblico/opzionale) e `GET /v2/my/factions` (`AgentToken`), `GET /v2/agents*`, `POST /v2/register`, `GET /v2/my/account`, `GET /v2/my/agent*`, `GET /v2/systems*` (fog-of-war `UNCHARTED`, grafo `visited_system`), rate limiter ed exception handler. | Integration test completi: registrazione agente, revoca via `reset_date`/`token_version`, `GET /v2/` leaderboards, visibilità sistemi/waypoint `UNCHARTED`, controllo fail-fast `401`. |
| **M2 — Fleet Nav, Lazy Reconciliation & Socket.IO** | `services/fleet_nav.py`, `GET /v2/my/ships*`, `dock`, `orbit`, `navigate`, `warp`, `jump` (grafo `jump_connected` + consumo `ANTIMATTER`), `PATCH /nav`, `GET /cooldown` (`200`/`204`), `DefaultNavigationSimulator`, `reconcile_ship_arrival` atomica con OCC (inclusa visibilità lazy per navi `IN_TRANSIT` con `route.arrival <= now`), `python-socketio` su `/v2/my/socket.io` ed emissione `systems.{systemSymbol}.departure`. | Test state machine completa, lazy arrival senza background loop (con test temporali controllati), cambio `flightMode` in transito, test Socket.IO sottoscrizione/emissione. |
| **M3 — Economia: Mercati, Cargo, Shipyard & Modifiche** | `services/fleet_cargo.py`, `services/fleet_shipyard.py`, `market_service.py`, `shipyard_service.py`, `GET /v2/market/supply-chain` (`AgentToken`), `GET .../market` (fog-of-war con lazy arrival), `purchase`, `sell`, `refuel` (incluso `fromCargo=true` senza `MARKETPLACE` e `MarketTransaction` a costo `0`), `jettison`, `transfer`, `GET .../shipyard` (fog-of-war con lazy arrival), `POST /v2/my/ships` (`ShipyardTransaction.shipSymbol = shipType`), `get/post repair`, `get/post scrap` (`local_market`), `modules/install|remove`, `mounts/install|remove` (`catalog_item` + `modificationsFee`), lazy `evolve_market` (con `construction`) ed `evolve_shipyard`. | Test di concorrenza (`asyncio.gather` su `mem://`) per verificare assenza di double-spend su crediti/cargo/mercato/cantiere tramite transazioni SurrealQL + OCC. |
| **M4 — Estrazione, Siphon, Survey, Raffinazione, Scan & Chart** | `services/fleet_resources.py`, `services/fleet_scan.py`, `DefaultExtractionSimulator`, `DefaultExplorationSimulator`, `SurveySigner` HMAC-SHA256 + tracking esaurimento `uses_remaining`, `survey`, `extract`, `extract/survey`, `siphon`, `refine`, `scan/systems|waypoints|ships` (ammessi anche `DOCKED`, proiezione DTO `Scanned*` nel backend, visibilità lazy su `scan/ships`), `chart` in `fleet_nav.py` (guard atomico `chart IS NONE` + `evaluate_chart_reward` + leaderboard). | Test anti-tampering firma `Survey`, esaurimento condiviso multi-nave in concorrenza, scan in `DOCKED`/`IN_ORBIT` con `UNCHARTED` visibili e stealth detection, aggiornamento `WaypointModifier`. |
| **M5 — Contratti, Costruzioni, Tuning Default & Conformità Totale** | `contract_service.py`, `DefaultContractSimulator`, `negotiate`, `accept`, `deliver`, `fulfill` (grafo `faction_reputation`), `GET/POST .../construction/supply` (sblocco `isUnderConstruction` e rimozione trait `UNDER_CONSTRUCTION`), tuning completo `sim/default/config.py` + worker opzionale `lastMarketUpdate`, suite contract test automatica su tutte le `64` operazioni (`60` path) OpenAPI v2.3.0 e test sostituzione integrale/parziale tramite `SimulationRegistry` e override granulari. | 100% dei `64` endpoint validati contro `/tmp/spacetraders_openapi.json` (`200`/`201`/`204`/`4xx`); end-to-end Docker Compose; test swap `SimulationBundle` senza modifiche al backend core. |
