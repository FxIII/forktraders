"""Autonomous gas-giant siphoner procedure (`SpaceTradersFSM` editable user script)."""

from __future__ import annotations

from forktraders_tui.procedures.fsm import SpaceTradersFSM


class AutoSiphoner(SpaceTradersFSM):
    """
    initial: ready
    transitions:
      - ready - start[in_transit]:sync_transit         -> navigating
      - ready - start[cargo_full]:set_market           -> navigating
      - ready - start[on_gas_giant]:set_current_site   -> harvesting
      - ready - start[has_gas_giant]:set_best_gas_giant -> navigating
      - ready - start                                  -> paused

      - navigating - arrived[going_to_market] -> selling
      - navigating - arrived[its_me]          -> harvesting
      - navigating - no_target                -> paused

      - harvesting - done[cargo_full]:set_market -> navigating
      - harvesting - done[on_cooldown]           -> cooldown
      - harvesting - done                        -> harvesting
      - cooldown   - cooldown_ready[its_me]      -> harvesting

      - selling - sold[has_gas_giant]:set_best_gas_giant -> navigating
      - selling - sold                                   -> paused

      - (ready, harvesting, cooldown) - sell_now[at_market]:set_market -> selling:
          key: s
          label: Sell Now
      - (ready, harvesting, cooldown) - sell_now:set_market -> navigating:
          key: s
          label: Sell Now
      - pause -> paused:
          key: p
          label: Pause
      - (paused, error) - resume -> ready:
          key: r
          label: Resume
    """

    name = "auto_siphoner"
