"""Autonomous probe scout procedure (`SpaceTradersFSM` editable user script)."""

from __future__ import annotations

from forktraders_tui.procedures.fsm import SpaceTradersFSM


class ProbeScout(SpaceTradersFSM):
    """
    initial: idle
    transitions:
      - (idle, ready) - start[in_transit]:sync_transit          -> navigating
      - (idle, ready) - start[single_scout_target]:set_next_scout -> watching
      - (idle, ready) - start[has_scout_targets]                -> scanning
      - (idle, ready) - start                                   -> idle

      - scanning   - scanned[single_scout_target]:set_next_scout -> watching
      - scanning   - scanned:set_next_scout                      -> navigating
      - navigating - arrived[its_me]                             -> scanning
      - navigating - no_target                                   -> idle
      - watching   - refresh                                     -> watching

      - (scanning, navigating, watching, idle) - restart:reset_tour -> ready:
          key: r
          label: Restart Tour
      - pause -> paused:
          key: p
          label: Pause
      - (paused, error) - resume -> ready:
          key: r
          label: Resume
    """

    name = "probe_scout"
