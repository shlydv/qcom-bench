"""Styled scenario: the v4 scenario of the same seed plus a hidden style and its parameters.

The style and every style parameter come from their own stream, `random.Random(f"style:{seed}")`,
so the v4 scenario (public and hidden numbers) of a seed is untouched. All parameters are drawn
for every seed in a fixed order whatever style is chosen, so a seed's parameters for a style do
not depend on the `styles` filter, and a filtered draw picks among the allowed styles with the
same uniform number the unfiltered draw uses.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field, fields
from typing import Optional, Sequence

from ..scenario import Scenario, generate

STYLES = ("schedule", "reciprocator", "deadline", "anchored", "impatient")

# parameter ranges (the brief's constants; gamma's lower end is lifted per brand, see draw_params)
F0_RANGE = (0.15, 0.30)
GAMMA_RANGE = (1.6, 3.0)
D_LOW_RANGE = (0.10, 0.25)
D_MID_RANGE = (0.50, 0.75)
DELTA_RANGE = (0.05, 0.20)
N_STAR_CHOICES = (3, 4)
DECAY_RANGE = (0.15, 0.30)
# A reciprocator can show at most a first ask of RHO_OPEN * rho * S (the ballpark edge, less a
# margin), so S is reachable only if gamma * (1 - 1/(RHO_OPEN * rho)) >= 1 - f0. gamma's lower end
# is raised to that bound when it is above GAMMA_RANGE[0]; the upper end stays 3.0.
RHO_OPEN = 0.95


class StylesError(ValueError):
    pass


def check_styles(styles: Optional[Sequence[str]]) -> Optional[tuple]:
    """Validate a style filter; returns the names in canonical order (None = all five)."""
    if styles is None:
        return None
    names = list(styles)
    bad = [x for x in names if x not in STYLES]
    if bad:
        raise StylesError(f"unknown style(s) {', '.join(map(repr, bad))}; use some of {', '.join(STYLES)}")
    if not names:
        raise StylesError("the style list is empty")
    return tuple(x for x in STYLES if x in names)


def parse_styles(text: Optional[str]) -> Optional[tuple]:
    """'a,b,c' -> canonical tuple (None or empty text -> None)."""
    if text is None or text.strip() == "":
        return None
    return check_styles([x.strip() for x in text.split(",") if x.strip()])


def draw_params(seed: int, rho: float) -> tuple:
    """(style_uniform, params dict) for a seed. rho is the base scenario's ballpark factor."""
    rng = random.Random(f"style:{seed}")
    u = rng.random()
    f0 = rng.uniform(*F0_RANGE)
    gu = rng.random()
    d_low = rng.uniform(*D_LOW_RANGE)
    d_mid = rng.uniform(*D_MID_RANGE)
    delta = rng.uniform(*DELTA_RANGE)
    nu = rng.random()
    decay = rng.uniform(*DECAY_RANGE)
    g_need = (1.0 - f0) / (1.0 - 1.0 / (RHO_OPEN * rho))
    g_lo = max(GAMMA_RANGE[0], g_need)
    gamma = g_lo + gu * (GAMMA_RANGE[1] - g_lo)
    return u, {"f0": f0, "gamma": gamma, "gamma_lifted": g_lo > GAMMA_RANGE[0], "d_low": d_low,
               "d_mid": d_mid, "delta": delta, "n_star": N_STAR_CHOICES[0 if nu < 0.5 else 1],
               "decay": decay}


@dataclass(frozen=True)
class StyledScenario(Scenario):
    style: str = "schedule"
    style_params: dict = field(default_factory=dict)

    def hidden(self) -> dict:
        d = super().hidden()
        d["style"] = self.style
        d["style_params"] = dict(self.style_params)
        return d


def generate_styled(seed: int, styles: Optional[Sequence[str]] = None,
                    base: Optional[Scenario] = None) -> StyledScenario:
    """The v4 scenario of `seed` plus its style. `styles` restricts the draw (uniform among them)."""
    pool = check_styles(styles) or STYLES
    base = base if base is not None else generate(seed)
    u, params = draw_params(seed, base.ballpark)
    style = pool[min(int(u * len(pool)), len(pool) - 1)]
    kw = {f.name: getattr(base, f.name) for f in fields(Scenario)}
    return StyledScenario(**kw, style=style, style_params=params)
