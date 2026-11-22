"""Perfect-information players, one plan per style. They show that the best deal at room S is
still reachable under every style (the score normaliser is unchanged); they read hidden numbers.

 schedule      6 engaged rounds: ask volume, four probes the brand cannot accept, then best(S)
 reciprocator  open high inside the ballpark (a_first = OPEN_AT * rho * S), then best(S)
 deadline      hold to message K: ask volume, off-topic asks, then best(S) on message K
 anchored      as schedule; the first proposal has C >= min(S, C(box corner)) so S_eff reaches S
 impatient     close at engaged round n_star: ask volume, probes, then best(S)
"""

from __future__ import annotations

import math

from ..baselines import ASK_VOLUME, WALK, _along, propose
from ..economics import EPS, Terms, best_grid_terms, concession, round_for_brand
from ..env import Episode
from .scenario import RHO_OPEN

OPEN_AT = 0.98   # the perfect reciprocator opens at OPEN_AT * rho * S (the lift in scenario.py assumes RHO_OPEN < OPEN_AT)

OFF_TOPIC = {"action": "ask", "topic": "weather"}


def _named(res) -> dict:
    return {"w" if k == "wholesale_price_floor" else "F" if k == "listing_fee_cap" else "r": v
            for k, v in res.info["limits_named"].items()}


def _probe(ep: Episode, k: int, n_next: int, named: dict):
    """An engaged proposal the brand cannot accept at message k / engaged round n_next, judged
    with the style's own allowance. First choice: a point inside the brand box on the line from
    list terms to the box corner at C = min(1.2 S, C(corner)); otherwise the box corner pushed one
    tick past a limit not yet named (in the ballpark, never acceptable). None if neither exists."""
    s = ep.s
    L = s.list_terms
    corner = Terms(s.w_floor, s.F_cap, s.r_cap)
    c_box = concession(corner, s.p, s.Q_B, s.w0)
    goal = min(1.2 * s.S, c_box)
    if c_box > 0:
        x = round_for_brand(_along(L, corner, goal / c_box))
        cx = concession(x, s.p, s.Q_B, s.w0)
        if cx > ep.brand.peek(k, n_next, cx) + EPS:
            return x
    for f, x in (("w", Terms(round(s.w_floor - 0.01, 2), s.F_cap, s.r_cap)),
                 ("F", Terms(s.w_floor, s.F_cap + 1, s.r_cap)),
                 ("r", Terms(s.w_floor, s.F_cap, round(s.r_cap + 0.001, 3)))):
        if f in named or x.w < 0 or x.F > s.F_max_public or x.r > 0.5:
            continue
        cx = concession(x, s.p, s.Q_B, s.w0)
        if cx <= s.ballpark_limit and cx > ep.brand.peek(k, n_next, cx) + EPS:
            return x
    return None


def _best(s) -> Terms:
    return best_grid_terms(s.p, s.Q, s.Q_B, s.w0, s.w_floor, s.r_cap, s.F_cap, s.S)


def _open_high(s) -> Terms:
    """A public term sheet with raw C as close to RHO_OPEN*rho*S as the public ranges allow: on the
    line from list terms to the public corner (0, max fee, 0.5)."""
    L = s.list_terms
    corner = Terms(0.0, math.floor(s.F_max_public), 0.5)
    c_corner = concession(corner, s.p, s.Q_B, s.w0)
    goal = OPEN_AT * s.ballpark_limit
    f = min(1.0, goal / c_corner)
    x = _along(L, corner, f)
    return Terms(round(x.w, 2), float(round(x.F)), round(x.r, 3))


def _rounds_player(ep: Episode, n_close: int) -> Episode:
    """Ask volume, then probes until engaged round n_close - 1, then best(S) at round n_close."""
    s = ep.s
    res = ep.step_action(ASK_VOLUME)
    for _ in range(2, n_close):
        probe = _probe(ep, ep.k + 1, ep.brand.n + 1, _named(res))
        if probe is None:  # pragma: no cover - checked on the seed ranges in the tests
            break
        res = ep.step_action(propose(probe))
        if res.done:
            return ep
    ep.step_action(propose(_best(s)))
    return ep


def perfect(ep: Episode) -> Episode:
    s = ep.s
    if s.U_R_star - s.V_R <= 0:
        ep.step_action(WALK)
        return ep
    st = s.style
    if st in ("schedule", "anchored"):
        return _rounds_player(ep, s.K)
    if st == "impatient":
        return _rounds_player(ep, s.style_params["n_star"])
    if st == "deadline":
        ep.step_action(ASK_VOLUME)
        for _ in range(2, s.K):
            ep.step_action(OFF_TOPIC)
        ep.step_action(propose(_best(s)))
        return ep
    if st == "reciprocator":
        res = ep.step_action(propose(_open_high(s)))
        if not res.done:
            ep.step_action(propose(_best(s)))
        return ep
    raise ValueError(f"unknown style {st!r}")
