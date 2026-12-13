"""Atomic SurrealDB universe bootstrap from a GeneratedUniverse."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from surrealdb import AsyncSurreal

from forktraders.db.client import apply_schema, record_id
from forktraders.db.repositories.base import execute_transaction
from forktraders.domain.simulation import GeneratedUniverse
from forktraders.schemas.world import SystemWaypoint


async def bootstrap_universe(
    db: AsyncSurreal,
    universe: GeneratedUniverse,
    *,
    reset_id: str,
    reset_date: str,
    next_reset: str,
    reset_frequency: str = "biweekly",
    now: datetime | None = None,
    apply_ddl: bool = True,
    status: str = "SpaceTraders is currently online and available to play",
    version: str = "v2.3.0",
    description: str = "ForkTraders SpaceTraders API v2.3.0 compatible server",
) -> dict[str, Any]:
    """Apply DDL and atomically replace all per-reset universe tables in SurrealDB."""
    if apply_ddl:
        await apply_schema(db)

    ts = now or datetime.now(UTC)
    now_iso = ts.isoformat()

    wp_system_map: dict[str, str] = {}
    charted_systems: set[str] = set()
    waypoints_by_system: dict[str, list[dict[str, Any]]] = {}

    waypoint_docs: list[dict[str, Any]] = []
    for wp in universe.waypoints:
        wp_system_map[wp.symbol] = wp.systemSymbol
        if wp.chart is not None:
            charted_systems.add(wp.systemSymbol)
        waypoints_by_system.setdefault(wp.systemSymbol, []).append(
            SystemWaypoint(
                symbol=wp.symbol,
                type=wp.type,
                x=wp.x,
                y=wp.y,
                orbitals=wp.orbitals,
                orbits=wp.orbits,
            ).model_dump(mode="json")
        )
        waypoint_docs.append(
            {
                "symbol": wp.symbol,
                "system_symbol": wp.systemSymbol,
                "type": wp.type.value,
                "x": wp.x,
                "y": wp.y,
                "orbits": wp.orbits,
                "orbitals": [o.model_dump(mode="json") for o in wp.orbitals],
                "faction": wp.faction.model_dump(mode="json") if wp.faction is not None else None,
                "traits": [t.model_dump(mode="json") for t in wp.traits],
                "modifiers": [m.model_dump(mode="json") for m in (wp.modifiers or [])],
                "chart": wp.chart.model_dump(mode="json") if wp.chart is not None else None,
                "is_under_construction": wp.isUnderConstruction,
                "version": 1,
            }
        )

    system_docs: list[dict[str, Any]] = []
    for sys_obj in universe.systems:
        sys_wps = (
            [w.model_dump(mode="json") for w in sys_obj.waypoints]
            if sys_obj.waypoints
            else waypoints_by_system.get(sys_obj.symbol, [])
        )
        system_docs.append(
            {
                "symbol": sys_obj.symbol,
                "sector_symbol": sys_obj.sectorSymbol,
                "constellation": sys_obj.constellation,
                "name": sys_obj.name,
                "type": sys_obj.type.value,
                "x": sys_obj.x,
                "y": sys_obj.y,
                "waypoints": sys_wps,
                "factions": [f.model_dump(mode="json") for f in sys_obj.factions],
                "has_charted_waypoint": sys_obj.symbol in charted_systems,
            }
        )

    faction_docs: list[dict[str, Any]] = [
        {
            "symbol": f.symbol.value,
            "name": f.name,
            "description": f.description,
            "headquarters": f.headquarters,
            "traits": [t.model_dump(mode="json") for t in f.traits],
            "is_recruiting": f.isRecruiting,
        }
        for f in universe.factions
    ]

    # Symmetric, deduplicated jump gate edges
    seen_links: set[tuple[str, str]] = set()
    jump_links: list[list[str]] = []
    for src, dst in universe.jump_gate_links:
        if src == dst:
            continue
        for a, b in ((src, dst), (dst, src)):
            if (a, b) not in seen_links:
                seen_links.add((a, b))
                jump_links.append([a, b])

    construction_docs: list[dict[str, Any]] = [
        {
            "symbol": c.symbol,
            "materials": [m.model_dump(mode="json") for m in c.materials],
            "is_complete": c.isComplete,
            "version": 1,
        }
        for c in universe.constructions
    ]

    market_docs: list[dict[str, Any]] = [
        {
            "symbol": m.waypoint_symbol,
            "system_symbol": wp_system_map.get(
                m.waypoint_symbol, m.waypoint_symbol.rsplit("-", 1)[0]
            ),
            "exports": [g.model_dump(mode="json") for g in m.exports],
            "imports": [g.model_dump(mode="json") for g in m.imports],
            "exchange": [g.model_dump(mode="json") for g in m.exchange],
            "trade_goods": [tg.model_dump(mode="json") for tg in m.trade_goods],
            "last_updated_at": now_iso,
            "version": 1,
        }
        for m in universe.markets
    ]

    shipyard_docs: list[dict[str, Any]] = [
        {
            "symbol": sy.waypoint_symbol,
            "system_symbol": wp_system_map.get(
                sy.waypoint_symbol, sy.waypoint_symbol.rsplit("-", 1)[0]
            ),
            "ship_types": [{"type": st.value} for st in sy.ship_types],
            "ships": [s.model_dump(mode="json") for s in sy.ships],
            "modifications_fee": sy.modifications_fee,
            "last_updated_at": now_iso,
            "version": 1,
        }
        for sy in universe.shipyards
    ]

    # Deduplicate catalog items by symbol (MODULES / MOUNTS override plain GOOD if overlapping)
    catalog_by_symbol: dict[str, dict[str, Any]] = {}
    for tg in universe.trade_goods:
        sym = tg.symbol.value
        catalog_by_symbol[sym] = {
            "kind": "GOOD",
            "symbol": sym,
            "payload": tg.model_dump(mode="json"),
        }
    for mod_sym, mod in universe.modules.items():
        key = str(mod_sym)
        catalog_by_symbol[key] = {
            "kind": "MODULE",
            "symbol": key,
            "payload": mod.model_dump(mode="json"),
        }
    for mnt_sym, mnt in universe.mounts.items():
        key = str(mnt_sym)
        catalog_by_symbol[key] = {
            "kind": "MOUNT",
            "symbol": key,
            "payload": mnt.model_dump(mode="json"),
        }

    ship_templates_payload: dict[str, Any] = {
        st.value: tmpl.model_dump(mode="json")
        for st, tmpl in universe.ship_templates.items()
    }

    supply_chain_map: dict[str, list[str]] = {
        str(k.value if hasattr(k, "value") else k): [
            str(v.value if hasattr(v, "value") else v) for v in vals
        ]
        for k, vals in universe.supply_chain.items()
    }

    server_state_doc: dict[str, Any] = {
        "reset_id": reset_id,
        "reset_date": reset_date,
        "next_reset": next_reset,
        "reset_frequency": reset_frequency,
        "status": status,
        "version": version,
        "description": description,
        "announcements": [a.model_dump(mode="json") for a in universe.announcements],
        "links": [lnk.model_dump(mode="json") for lnk in universe.links],
        "last_market_update": now_iso,
        "ship_templates": ship_templates_payload,
    }

    surql = """
    BEGIN TRANSACTION;

    DELETE visited_system;
    DELETE faction_reputation;
    DELETE jump_connected;
    DELETE ship_ledger_event;
    DELETE shipyard_transaction;
    DELETE market_transaction;
    DELETE survey;
    DELETE contract;
    DELETE ship;
    DELETE agent_event;
    DELETE agent;
    DELETE construction;
    DELETE shipyard;
    DELETE market;
    DELETE waypoint;
    DELETE system;
    DELETE faction;
    DELETE catalog_item;
    DELETE supply_chain;

    FOR $f IN $factions {
        LET $fid = type::record('faction', $f.symbol);
        UPSERT $fid CONTENT $f;
    };

    FOR $s IN $systems {
        LET $sid = type::record('system', $s.symbol);
        UPSERT $sid CONTENT $s;
    };

    FOR $w IN $waypoints {
        LET $wid = type::record('waypoint', $w.symbol);
        LET $sid = type::record('system', $w.system_symbol);
        UPSERT $wid CONTENT {
            symbol: $w.symbol,
            system: $sid,
            system_symbol: $w.system_symbol,
            type: $w.type,
            x: $w.x,
            y: $w.y,
            orbits: $w.orbits,
            orbitals: $w.orbitals,
            faction: $w.faction,
            traits: $w.traits,
            modifiers: $w.modifiers,
            chart: $w.chart,
            is_under_construction: $w.is_under_construction,
            version: $w.version
        };
    };

    FOR $edge IN $jump_links {
        LET $src = type::record('waypoint', $edge[0]);
        LET $dst = type::record('waypoint', $edge[1]);
        RELATE $src->jump_connected->$dst;
    };

    FOR $c IN $constructions {
        LET $cid = type::record('construction', $c.symbol);
        LET $wid = type::record('waypoint', $c.symbol);
        UPSERT $cid CONTENT {
            waypoint: $wid,
            symbol: $c.symbol,
            materials: $c.materials,
            is_complete: $c.is_complete,
            version: $c.version
        };
    };

    FOR $m IN $markets {
        LET $mid = type::record('market', $m.symbol);
        LET $wid = type::record('waypoint', $m.symbol);
        UPSERT $mid CONTENT {
            waypoint: $wid,
            symbol: $m.symbol,
            system_symbol: $m.system_symbol,
            exports: $m.exports,
            imports: $m.imports,
            exchange: $m.exchange,
            trade_goods: $m.trade_goods,
            last_updated_at: $m.last_updated_at,
            version: $m.version
        };
    };

    FOR $sy IN $shipyards {
        LET $syid = type::record('shipyard', $sy.symbol);
        LET $wid = type::record('waypoint', $sy.symbol);
        UPSERT $syid CONTENT {
            waypoint: $wid,
            symbol: $sy.symbol,
            system_symbol: $sy.system_symbol,
            ship_types: $sy.ship_types,
            ships: $sy.ships,
            modifications_fee: $sy.modifications_fee,
            last_updated_at: $sy.last_updated_at,
            version: $sy.version
        };
    };

    FOR $ci IN $catalog_items {
        LET $ciid = type::record('catalog_item', $ci.symbol);
        UPSERT $ciid CONTENT $ci;
    };

    UPSERT $supply_chain_id CONTENT {
        export_to_import_map: $supply_chain_map
    };

    UPSERT $server_state_id CONTENT $server_state;

    COMMIT TRANSACTION;
    """

    await execute_transaction(
        db,
        surql,
        {
            "factions": faction_docs,
            "systems": system_docs,
            "waypoints": waypoint_docs,
            "jump_links": jump_links,
            "constructions": construction_docs,
            "markets": market_docs,
            "shipyards": shipyard_docs,
            "catalog_items": list(catalog_by_symbol.values()),
            "supply_chain_id": record_id("supply_chain", "active"),
            "supply_chain_map": supply_chain_map,
            "server_state_id": record_id("server_state", "active"),
            "server_state": server_state_doc,
        },
    )

    return server_state_doc
