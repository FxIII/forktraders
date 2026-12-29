"""Unit tests for `forktraders_tui.query` (`Mask`, `QueryList`, `wrap_box`)."""

from __future__ import annotations

import json

import pytest
from box import Box

from forktraders_tui.query import Mask, QueryList, wrap_box


def _sample_waypoints() -> QueryList:
    return wrap_box(
        [
            {
                "symbol": "X1-A1",
                "type": "MOON",
                "x": 10,
                "y": 0,
                "traits": [{"symbol": "MARKETPLACE"}, {"symbol": "OUTPOST"}],
            },
            {
                "symbol": "X1-A2",
                "type": "ASTEROID",
                "x": 50,
                "y": 20,
                "traits": [{"symbol": "MINERAL_DEPOSITS"}],
            },
            {
                "symbol": "X1-A3",
                "type": "ASTEROID",
                "x": 150,
                "y": -10,
                "traits": [{"symbol": "MARKETPLACE"}, {"symbol": "MINERAL_DEPOSITS"}],
            },
        ]
    )


def test_projection_and_list_equality_compat() -> None:
    wps = _sample_waypoints()
    assert isinstance(wps, QueryList)
    assert wps.symbol == ["X1-A1", "X1-A2", "X1-A3"]
    assert wps.type == ["MOON", "ASTEROID", "ASTEROID"]
    assert wps.x.sum() == 210
    assert wps.x.min() == 10
    assert wps.x.max() == 150
    assert wps.to_list()[0]["symbol"] == "X1-A1"


def test_mask_operators_and_indexing() -> None:
    wps = _sample_waypoints()
    m_moon = wps.type == "MOON"
    assert isinstance(m_moon, Mask)
    assert m_moon == [True, False, False]
    assert wps[m_moon].symbol == ["X1-A1"]

    m_near_ast = (wps.type == "ASTEROID") & (wps.x < 100)
    assert wps[m_near_ast].symbol == ["X1-A2"]

    m_either = (wps.type == "MOON") | (wps.x > 100)
    assert wps[m_either].symbol == ["X1-A1", "X1-A3"]

    assert wps[~(wps.type == "ASTEROID")].symbol == ["X1-A1"]

    assert wps[wps.type.isin(["MOON"])].symbol == ["X1-A1"]
    assert wps[wps.type.contains("ASTEROID")].symbol == ["X1-A2", "X1-A3"]
    assert wps[wps.x.not_none()].symbol == ["X1-A1", "X1-A2", "X1-A3"]

    with pytest.raises(ValueError, match="Mask length mismatch"):
        _ = m_moon & [True, False]


def test_where_first_sort_group_index_unique_flatten() -> None:
    wps = _sample_waypoints()
    assert wps.where(type="ASTEROID").symbol == ["X1-A2", "X1-A3"]
    assert wps.where(lambda w: w.x >= 50).symbol == ["X1-A2", "X1-A3"]
    assert wps.where(wps.x < 60).symbol == ["X1-A1", "X1-A2"]

    first_ast = wps.first(type="ASTEROID")
    assert first_ast is not None
    assert first_ast.symbol == "X1-A2"
    assert wps.first(type="GAS_GIANT") is None

    assert wps.sort_by("x", reverse=True).symbol == ["X1-A3", "X1-A2", "X1-A1"]

    grouped = wps.group_by("type")
    assert isinstance(grouped, Box)
    assert isinstance(grouped.ASTEROID, QueryList)
    assert grouped.ASTEROID.symbol == ["X1-A2", "X1-A3"]

    indexed = wps.index_by("symbol")
    assert indexed["X1-A2"].type == "ASTEROID"

    assert wps.type.unique() == ["MOON", "ASTEROID"]
    assert wps.traits.flatten().symbol.unique() == [
        "MARKETPLACE",
        "OUTPOST",
        "MINERAL_DEPOSITS",
    ]


def test_join_does_not_mutate_store() -> None:
    raw_wps = [
        {"symbol": "X1-A1", "type": "MOON"},
        {"symbol": "X1-A2", "type": "ASTEROID"},
    ]
    raw_markets = {
        "X1-A1": {"symbol": "X1-A1", "exchange": [{"symbol": "FUEL"}]},
    }
    wps = wrap_box(raw_wps)
    markets = wrap_box(raw_markets)

    joined = wps.join(markets, on="symbol", into="market")
    assert joined[0].market.exchange.symbol == ["FUEL"]
    assert joined[1].market is None
    assert "market" not in raw_wps[0]
    assert "market" not in wps[0]


def test_wrap_box_nested_lists_and_live_default_box() -> None:
    raw_ship = {
        "symbol": "SHIP-1",
        "cargo": {
            "units": 15,
            "inventory": [
                {"symbol": "IRON_ORE", "units": 10},
                {"symbol": "ICE_WATER", "units": 5},
            ],
        },
    }
    ship = wrap_box(raw_ship)
    assert isinstance(ship, Box)
    assert isinstance(ship.cargo.inventory, QueryList)
    assert ship.cargo.inventory.symbol == ["IRON_ORE", "ICE_WATER"]
    assert ship.cargo.inventory.units.sum() == 15
    assert ship == raw_ship
    assert json.loads(json.dumps(ship.to_dict())) == raw_ship

    live_ctx = Box(default_box=True)
    live_ctx.queue = [{"op": "goto"}]
    wrapped_ctx = wrap_box(live_ctx)
    assert wrapped_ctx is live_ctx
    wrapped_ctx.flag = True
    assert live_ctx.flag is True


def test_querylist_elementwise_comparison_between_two_querylists() -> None:
    deliver = wrap_box(
        [
            {"tradeSymbol": "IRON_ORE", "unitsRequired": 100, "unitsFulfilled": 20},
            {"tradeSymbol": "COPPER_ORE", "unitsRequired": 50, "unitsFulfilled": 50},
        ]
    )
    mask_gt = deliver.unitsRequired > deliver.unitsFulfilled
    assert isinstance(mask_gt, Mask)
    assert mask_gt == [True, False]
    assert deliver[mask_gt].tradeSymbol == ["IRON_ORE"]

    assert deliver.unitsRequired.eq(deliver.unitsFulfilled) == [False, True]
    assert (deliver.unitsRequired >= deliver.unitsFulfilled) == [True, True]

    with pytest.raises(ValueError, match="QueryList length"):
        _ = deliver.unitsRequired > QueryList([1])

