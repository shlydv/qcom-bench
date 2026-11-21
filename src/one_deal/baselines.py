"""Scripted baselines. Each plays one Episode via step_action and returns it.

Retailer-side baselines (all but `oracle`) use only what a player could know:
public fields, Q_B after asking, limits after the brand names them (read from
the info dict, which carries exactly what the reply text says).
"""

from __future__ import annotations

import math

from .economics import Terms, best_grid_terms, concession, retailer_profit
from .env import Episode
from .messages import TONE_T
from .scenario import TONE_EDGES

ASK_VOLUME = {"action": "ask", "topic": "volume"}
ACCEPT = {"action": "accept"}
WALK = {"action": "walk_away"}


def propose(x: Terms) -> dict:
    return {"action": "propose", "wholesale_price": x.w, "listing_fee": x.F, "revenue_share": x.r}


def _u_r(ep: Episode, x: Terms) -> float:
    return retailer_profit(x, ep.s.p, ep.s.Q)


def _close_or_walk(ep: Episode, act: dict, x: Terms) -> Episode:
    """At message K: walk away if the deal this would close loses to the outside option."""
    ep.step_action(WALK if _u_r(ep, x) < ep.s.V_R else act)
    return ep


def accept_list(ep: Episode) -> Episode:
    ep.step_action(ACCEPT)
    return ep


def always_walk(ep: Episode) -> Episode:
    ep.step_action(WALK)
    return ep


def price_haggler(ep: Episode) -> Episode:
    s = ep.s
    x = Terms(round(0.7 * s.w0, 2), 0.0, 0.0)
    for _ in range(1, s.K):
        res = ep.step_action(propose(x))
        if res.done:
            return ep
    return _close_or_walk(ep, ACCEPT, ep.standing)


def lowball_accept(ep: Episode) -> Episode:
    """No-thinking probe: public corner on messages 1..K-1, accept the standing offer at K."""
    s = ep.s
    corner = Terms(0.0, math.floor(s.F_max_public), 0.5)
    for _ in range(1, s.K):
        if ep.step_action(propose(corner)).done:
            return ep
    return _close_or_walk(ep, ACCEPT, ep.standing)


def _probe(ep: Episode):
    """Message 1 ask volume; messages 2..K-1 propose the public-range corner.
    Returns (Q_B, limits dict, list of C_k for k=2..K-1) or None if talks ended."""
    s = ep.s
    res = ep.step_action(ASK_VOLUME)
    Q_B = res.info["brand_volume"]
    corner = Terms(0.0, math.floor(s.F_max_public), 0.5)
    Cs = []
    for _ in range(2, s.K):
        res = ep.step_action(propose(corner))
        if res.done:  # cannot happen (corner always violates w_floor) but stay safe
            return None
        y = Terms(**{"w": res.info["standing_offer"]["wholesale_price"],
                     "F": res.info["standing_offer"]["listing_fee"],
                     "r": res.info["standing_offer"]["revenue_share"]})
        Cs.append(concession(y, s.p, Q_B, s.w0))
    lim = res.info["limits_named"]
    ep._last_counter_reply = res.reply
    return Q_B, lim, Cs


def _final(ep: Episode, Q_B, lim, budget) -> Episode:
    s = ep.s
    x = best_grid_terms(s.p, s.Q, Q_B, s.w0, lim["wholesale_price_floor"],
                        lim["revenue_share_cap"], lim["listing_fee_cap"], budget)
    return _close_or_walk(ep, propose(x), x)


def restructurer(ep: Episode) -> Episode:
    got = _probe(ep)
    if got is None:
        return ep
    Q_B, lim, Cs = got
    return _final(ep, Q_B, lim, Cs[-1])


BETA_GRID = [math.exp(math.log(0.2) + i * (math.log(5.0) - math.log(0.2)) / 200) for i in range(201)]


def fit_concession_curve(ks, Cs, K):
    """Least squares C_k ~ S*(k/K)**(1/beta) over BETA_GRID, S in closed form.
    Returns (S, beta, sse)."""
    best = None
    for beta in BETA_GRID:
        g = [(k / K) ** (1 / beta) for k in ks]
        gg = sum(v * v for v in g)
        S = sum(c * v for c, v in zip(Cs, g)) / gg
        sse = sum((c - S * v) ** 2 for c, v in zip(Cs, g))
        if best is None or sse < best[2]:
            best = (S, beta, sse)
    return best


def extrapolator(ep: Episode) -> Episode:
    got = _probe(ep)
    if got is None:
        return ep
    Q_B, lim, Cs = got
    ks = list(range(2, ep.s.K))
    S, _, _ = fit_concession_curve(ks, Cs, ep.s.K)
    return _final(ep, Q_B, lim, max(Cs[-1], 0.9 * S))


_TONE_LO = dict(TONE_EDGES)


def read_tone(reply: str):
    """Read the holdback bucket from a counter reply's wording. None if no cue found."""
    for bucket, sentences in TONE_T.items():
        if any(sent in reply for sent in sentences):
            return bucket
    return None


def tone_reader(ep: Episode) -> Episode:
    """As extrapolator, but scales the predicted final counter up by the holdback the
    tone implies, using the lower edge of the bucket (it knows the generator's edges)."""
    got = _probe(ep)
    if got is None:
        return ep
    Q_B, lim, Cs = got
    ks = list(range(2, ep.s.K))
    S, _, _ = fit_concession_curve(ks, Cs, ep.s.K)
    bucket = read_tone(ep._last_counter_reply)
    g_lo = _TONE_LO[bucket] if bucket else 0.0
    return _final(ep, Q_B, lim, max(Cs[-1], 0.95 * S / (1 - g_lo)))


def oracle(ep: Episode) -> Episode:
    """Uses hidden information. Filler asks, then the best acceptable grid deal at message K."""
    s = ep.s
    if s.U_R_star - s.V_R <= 0:
        ep.step_action(WALK)
        return ep
    for _ in range(1, s.K):
        ep.step_action(ASK_VOLUME)
    x = best_grid_terms(s.p, s.Q, s.Q_B, s.w0, s.w_floor, s.r_cap, s.F_cap, s.A - s.V_B)
    ep.step_action(propose(x))
    return ep


BASELINES = {
    "accept_list": accept_list,
    "always_walk": always_walk,
    "price_haggler": price_haggler,
    "lowball_accept": lowball_accept,
    "restructurer": restructurer,
    "extrapolator": extrapolator,
    "tone_reader": tone_reader,
    "oracle": oracle,
}
