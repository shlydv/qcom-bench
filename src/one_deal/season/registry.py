"""Every season player by name: scripted baselines and adversaries (`baselines.py`), the four
uninformed strategy players, the three regime readers (`regime_oracle_chooser` is not a legal player), their signal-shuffled variants and their naive-ordering variants
(`strategies.py`)."""

from __future__ import annotations

from .baselines import ALL_PLAYERS
from .strategies import STYLES, make_player, make_reader

STRATEGY = {name: make_player(name) for name in STYLES}
SHUFFLED = {f"{name}_shuffled": make_player(name, shuffle=True) for name in STYLES}
NAIVE = {f"{name}_naive": make_player(name, naive=True) for name in STYLES}
READERS = {"regime_reader": make_reader("own"), "regime_reader_shuffled": make_reader("shuffled"),
           "regime_oracle_chooser": make_reader("oracle")}


def all_players() -> dict:
    return {**ALL_PLAYERS, **STRATEGY, **SHUFFLED, **NAIVE, **READERS}
