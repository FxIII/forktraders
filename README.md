# ForkTraders

Server compatibile con la **SpaceTraders API v2.3.0** (64 operazioni), in Python 3.14 + FastAPI + SurrealDB.
Architettura e decisioni: [docs/DESIGN.md](docs/DESIGN.md).

## Avvio rapido

```bash
uv sync
docker compose up -d surrealdb            # oppure usa un DB embedded (vedi sotto)

uv run forktraders-cli reset-universe     # genera l'universo
uv run forktraders-cli create-account --json   # stampa l'AccountToken
uv run uvicorn forktraders.main:app --port 8000
```

Registrazione agente: `POST /v2/register` con `Authorization: Bearer <AccountToken>` e body `{"symbol": "MIOAGENTE", "faction": "COSMIC"}`.

Configurazione via variabili `ST_*` (vedi `src/forktraders/config.py`), es. `ST_SURREAL_URL=surrealkv://./data/dev.db`
per un DB embedded senza Docker (CLI e server non possono aprire lo stesso file insieme).

## Simulazione

Le regole non codificate dall'API (volo, prezzi, estrazione, contratti, universo...) stanno dietro 8 `Protocol`
in `src/forktraders/domain/simulation.py`. L'implementazione di default è in `src/forktraders/sim/default/`
(parametri `ST_SIM_DEFAULT__*`); si sostituisce con `ST_SIM_PROFILE` o con override per sottosistema
(`ST_SIM_MARKET=modulo:factory`, ...).

## Test

```bash
uv run pytest
```
