"""Scripted players for the styles environment: every one-deal baseline (they run unchanged on a
StyledEpisode), the per-style perfect-information player, an uninformed style reader and
adversarial players that look for cheap points in the style rules."""

from __future__ import annotations

from ..baselines import BASELINES
from .oracle import perfect

STYLE_PLAYERS = dict(BASELINES)
STYLE_PLAYERS["style_oracle"] = perfect


def register(name):
    def deco(fn):
        STYLE_PLAYERS[name] = fn
        return fn
    return deco


from . import players  # noqa: E402,F401  (registers the scripted players)
