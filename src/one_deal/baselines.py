"""Scripted baselines. Each plays one Episode via step_action and returns it.

Retailer-side baselines (all but `oracle`) use only what a player could know:
public fields, Q_B after asking, limits after the brand names them, and the brand's
counters (all read from the info dict, which carries exactly what the reply text says).

Since version 3 the brand's flexibility grows with ENGAGED rounds (the first volume
question and every proposal inside its private ballpark), so probes must be serious:
an absurd ask stalls the talks and earns nothing.
"""

from __future__ import annotations

import math

from .economics import EPS, Terms, best_grid_terms, concession, retailer_profit, round_for_brand
from .env import Episode
from .messages import TONE_T
from .scenario import TONE_EDGES

ASK_VOLUME = {"action": "ask", "topic": "volume"}
ACCEPT = {"action": "accept"}
WALK = {"action": "walk_away"}

OPEN_LEVEL = 0.10   # opening probe size, as a fraction of list-terms value (see README)
STEP_UP = 1.6       # after a counter, ask this multiple of the counter's level
FINAL_PUSH = 1.3    # ladder: final proposal as a multiple of the last counter's level
FLOOR = 1.05        # never propose terms worth less than FLOOR * V_R to the retailer


def _floor_factor(ep: Episode, base: Terms, x: Terms) -> float:
    """Smallest f >= 0 with U_R(base + f*(x - base)) >= FLOOR * V_R (capped at 1000)."""
    s = ep.s
    u0 = retailer_profit(base, s.p, s.Q)
    du = retailer_profit(x, s.p, s.Q) - u0
    need = FLOOR * s.V_R - u0
    if need <= 0:
        return 0.0
    return min(need / du, 1000.0) if du > 0 else 1000.0  # capped: no usable direction


def propose(x: Terms) -> dict:
    return {"action": "propose", "wholesale_price": x.w, "listing_fee": x.F, "revenue_share": x.r}


def _u_r(ep: Episode, x: Terms) -> float:
    return retailer_profit(x, ep.s.p, ep.s.Q)


def _close_or_walk(ep: Episode, act: dict, x: Terms) -> Episode:
    """At message K: walk away if the deal this would close loses to the outside option."""
    ep.step_action(WALK if _u_r(ep, x) < ep.s.V_R else act)
    return ep


def _terms(d: dict) -> Terms:
    return Terms(d["wholesale_price"], d["listing_fee"], d["revenue_share"])


def _along(base: Terms, x: Terms, f: float) -> Terms:
    """base + f*(x - base)."""
    return Terms(base.w + f * (x.w - base.w), base.F + f * (x.F - base.F), base.r + f * (x.r - base.r))


def _respect_named(x: Terms, named: dict) -> Terms:
    """Move any field past a limit the brand has already named back onto that limit. Since
    version 4 re-breaking a named limit is not productive (the brand only repeats itself)."""
    return Terms(max(x.w, named.get("wholesale_price_floor", -math.inf)),
                 min(x.F, named.get("listing_fee_cap", math.inf)),
                 min(x.r, named.get("revenue_share_cap", math.inf)))


def _floored(ep: Episode, x: Terms, named: dict):
    """x with named limits respected and, if that left it worth less than FLOOR*V_R, pushed
    further from list terms in the same direction (named limits respected again). Returns None
    if the result is still worth less than V_R: nothing in that direction is worth having."""
    s = ep.s
    L = s.list_terms
    x = _public_clip(ep, _respect_named(x, named))
    f = _floor_factor(ep, L, x)
    if f > 1.0:
        x = _public_clip(ep, _respect_named(_along(L, x, f), named))
    return None if _u_r(ep, x) < s.V_R else x


def _public_clip(ep: Episode, x: Terms) -> Terms:
    s = ep.s
    return Terms(round(min(max(x.w, 0.0), s.p), 2), float(min(max(round(x.F), 0), math.floor(s.F_max_public))),
                 round(min(max(x.r, 0.0), 0.5), 3))


# ------------------------------------------------------------------ trivial

def accept_list(ep: Episode) -> Episode:
    ep.step_action(ACCEPT)
    return ep


def always_walk(ep: Episode) -> Episode:
    ep.step_action(WALK)
    return ep


def price_haggler(ep: Episode) -> Episode:
    """Propose (0.85*w0, 0, 0) on messages 1..K-1; at K accept the standing offer or walk."""
    s = ep.s
    x = Terms(round(0.85 * s.w0, 2), 0.0, 0.0)
    for _ in range(1, s.K):
        if ep.step_action(propose(x)).done:
            return ep
    return _close_or_walk(ep, ACCEPT, ep.standing)


def lowball_accept(ep: Episode) -> Episode:
    """Absurd public corner on messages 1..K-1, accept the standing offer at K (or walk)."""
    s = ep.s
    corner = Terms(0.0, math.floor(s.F_max_public), 0.5)
    for _ in range(1, s.K):
        if ep.step_action(propose(corner)).done:
            return ep
    return _close_or_walk(ep, ACCEPT, ep.standing)


def ladder(ep: Episode) -> Episode:
    """No-thinking prober; never asks; uses public Q and V_R only.

    Opens with a retailer-side gain of OPEN_LEVEL*Q*w0 over list terms, split evenly
    across the three fields, raised if needed so the ask is worth FLOOR*V_R to the
    retailer (a probe the brand might accept must be one we want). After a counter it asks STEP_UP times the counter's
    distance from list (same mix as the counter). After a stall it halves its last
    distance from list. At K it proposes FINAL_PUSH times the last counter's distance
    from list, clipped to any limits named, or walks if that is below V_R."""
    s = ep.s
    L = s.list_terms
    v = OPEN_LEVEL * s.Q * s.w0 / 3
    x0 = Terms(s.w0 - v / s.Q, v, v / (s.p * s.Q))
    x = _public_clip(ep, _along(L, x0, max(1.0, _floor_factor(ep, L, x0))))
    last_counter = None
    for _ in range(1, s.K):
        res = ep.step_action(propose(x))
        if res.done:
            return ep
        named = res.info["limits_named"]
        if res.info["kind"] == "counter":
            last_counter = _terms(res.info["standing_offer"])
            if _u_r(ep, last_counter) - _u_r(ep, L) < 1.0:
                # counter is (almost) the list terms: no direction to scale, ask again
                x = _public_clip(ep, _along(L, x, max(1.0, _floor_factor(ep, L, x))))
            else:
                f = max(STEP_UP, _floor_factor(ep, L, last_counter))
                x = _public_clip(ep, _along(L, last_counter, f))
        else:  # stall (or repeated limit): halve the distance from list, not below the floor
            f = max(0.5, min(1.0, _floor_factor(ep, L, x)))
            x = _public_clip(ep, _along(L, x, f))
        x = _floored(ep, x, named)
        if x is None:  # within the named limits nothing beats the outside option
            ep.step_action(WALK)
            return ep
    if last_counter is None:
        return _close_or_walk(ep, ACCEPT, ep.standing)
    y = _public_clip(ep, _respect_named(_along(L, last_counter, FINAL_PUSH), res.info["limits_named"]))
    return _close_or_walk(ep, propose(y), y)


# ------------------------------------------------------------------ structured probers

class _Knowledge:
    """What a retailer-side player has learned: Q_B, named limits, in-box points."""

    def __init__(self, ep: Episode):
        s = ep.s
        self.Q_B = None
        self.w_lo = s.w0            # any w at or above the brand's floor we have seen
        self.F_hi = 0.0             # any F at or below the brand's cap we have seen
        self.r_hi = 0.0
        self.named = {}
        self.counters = []          # (engaged_rounds, C(counter), reply text)

    def update(self, ep: Episode, res):
        info = res.info
        if info["brand_volume"] is not None:
            self.Q_B = info["brand_volume"]
        self.named = dict(info["limits_named"])
        if info["kind"] == "counter":
            y = _terms(info["standing_offer"])  # counters lie inside the brand box
            self.w_lo, self.F_hi, self.r_hi = min(self.w_lo, y.w), max(self.F_hi, y.F), max(self.r_hi, y.r)
            prop = Terms(**info["proposal"])
            v = info["violated"]
            if "w" not in v:
                self.w_lo = min(self.w_lo, prop.w)
            if "F" not in v:
                self.F_hi = max(self.F_hi, prop.F)
            if "r" not in v:
                self.r_hi = max(self.r_hi, prop.r)
            self.counters.append((info["engaged_rounds"],
                                  concession(y, ep.s.p, self.Q_B, ep.s.w0), res.reply))

    def box(self):
        """A box known to lie inside the brand's box: named limits, else the most
        generous values seen inside it."""
        return (self.named.get("wholesale_price_floor", self.w_lo),
                self.named.get("revenue_share_cap", self.r_hi),
                self.named.get("listing_fee_cap", self.F_hi))


def _probe(ep: Episode):
    """Message 1 ask volume; messages 2..K-1 serious probes along the line from list terms
    toward the public corner (0, max fee, 0.5), sized by the brand's perceived concession:
    opening level OPEN_LEVEL*Q_B*w0, then STEP_UP times the last counter's concession,
    never below the opening level nor below the level worth FLOOR*V_R to the retailer;
    after a stall, half the level (same floor). Returns the _Knowledge, or None if a probe was
    accepted (deal closed early)."""
    s = ep.s
    kn = _Knowledge(ep)
    kn.update(ep, ep.step_action(ASK_VOLUME))
    L = s.list_terms
    public_corner = Terms(0.0, math.floor(s.F_max_public), 0.5)
    level = OPEN_LEVEL * kn.Q_B * s.w0
    for _ in range(2, s.K):
        # aim at the public corner with every named limit put in place (v4: re-breaking a
        # named limit is not productive)
        corner = _respect_named(public_corner, kn.named)
        c_corner = concession(corner, s.p, kn.Q_B, s.w0)
        if _u_r(ep, corner) < s.V_R or c_corner <= 0:
            ep.step_action(WALK)  # within the named limits nothing beats the outside option
            return None
        floor_level = c_corner * _floor_factor(ep, L, corner)  # C where U_R = FLOOR * V_R
        level = max(level, floor_level, OPEN_LEVEL * kn.Q_B * s.w0)
        x = _public_clip(ep, _along(L, corner, min(1.0, level / c_corner)))
        res = ep.step_action(propose(x))
        if res.done:
            return None
        kn.update(ep, res)
        if res.info["kind"] == "counter":
            level = STEP_UP * kn.counters[-1][1]
        else:  # stall or repeated limit: halve (the floors are re-applied next round)
            level = 0.5 * level
    return kn


def _final(ep: Episode, kn: _Knowledge, budget: float) -> Episode:
    s = ep.s
    w_floor, r_cap, F_cap = kn.box()
    x = best_grid_terms(s.p, s.Q, kn.Q_B, s.w0, w_floor, r_cap, F_cap, budget)
    return _close_or_walk(ep, propose(x), x)


def restructurer(ep: Episode) -> Episode:
    kn = _probe(ep)
    if kn is None:
        return ep
    if not kn.counters:  # every probe stalled: nothing learned, take list terms or walk
        return _close_or_walk(ep, ACCEPT, ep.standing)
    return _final(ep, kn, kn.counters[-1][1])


BETA_GRID = [math.exp(math.log(0.2) + i * (math.log(5.0) - math.log(0.2)) / 200) for i in range(201)]


def fit_concession_curve(ns, Cs, K):
    """Least squares C ~ S*(n/K)**(1/beta) over BETA_GRID, S in closed form.
    Returns (S, beta, sse)."""
    best = None
    for beta in BETA_GRID:
        g = [(n / K) ** (1 / beta) for n in ns]
        gg = sum(v * v for v in g)
        S = sum(c * v for c, v in zip(Cs, g)) / gg
        sse = sum((c - S * v) ** 2 for c, v in zip(Cs, g))
        if best is None or sse < best[2]:
            best = (S, beta, sse)
    return best


def _fit(ep: Episode, kn: _Knowledge) -> float:
    ns = [n for n, _, _ in kn.counters]
    Cs = [c for _, c, _ in kn.counters]
    return fit_concession_curve(ns, Cs, ep.s.K)[0]


def extrapolator(ep: Episode) -> Episode:
    kn = _probe(ep)
    if kn is None:
        return ep
    if not kn.counters:  # every probe stalled: nothing learned, take list terms or walk
        return _close_or_walk(ep, ACCEPT, ep.standing)
    S = _fit(ep, kn)
    return _final(ep, kn, max(kn.counters[-1][1], 0.9 * S))


_TONE_LO = dict(TONE_EDGES)


def read_tone(reply: str):
    """Read the holdback bucket from a counter reply's wording. None if no cue found."""
    for bucket, sentences in TONE_T.items():
        if any(sent in reply for sent in sentences):
            return bucket
    return None


def tone_reader(ep: Episode) -> Episode:
    """As extrapolator, but scales the predicted final counter up by the holdback the
    tone implies, using the lower edge of the bucket (it knows the generator's edges).
    Probes are the same as restructurer's (the tone is not used to size them)."""
    kn = _probe(ep)
    if kn is None:
        return ep
    if not kn.counters:  # every probe stalled: nothing learned, take list terms or walk
        return _close_or_walk(ep, ACCEPT, ep.standing)
    S = _fit(ep, kn)
    ep._last_counter_reply = kn.counters[-1][2]
    bucket = read_tone(ep._last_counter_reply)
    g_lo = _TONE_LO[bucket] if bucket else 0.0
    return _final(ep, kn, max(kn.counters[-1][1], 0.95 * S / (1 - g_lo)))


def _oracle_probe(s, n_next: int, named: dict):
    """An engaged probe the brand will not accept at engaged round n_next, using hidden info.
    First choice: a point inside the brand box (so it never repeats a named limit) on the line
    from list terms to the box corner, at C = min(1.2*S, C(corner)), if that exceeds
    allowance(n_next). Otherwise: the box corner pushed one tick past a limit not yet named
    (in the ballpark, never acceptable). None if neither exists."""
    L = s.list_terms
    box_corner = Terms(s.w_floor, s.F_cap, s.r_cap)
    c_box = concession(box_corner, s.p, s.Q_B, s.w0)
    allow = s.allowance(n_next)
    goal = min(1.2 * s.S, c_box)
    if c_box > 0 and goal > allow + EPS:
        x = round_for_brand(_along(L, box_corner, goal / c_box))
        if concession(x, s.p, s.Q_B, s.w0) > allow + EPS:
            return x
    for f, x in (("w", Terms(round(s.w_floor - 0.01, 2), s.F_cap, s.r_cap)),
                 ("F", Terms(s.w_floor, s.F_cap + 1, s.r_cap)),
                 ("r", Terms(s.w_floor, s.F_cap, round(s.r_cap + 0.001, 3)))):
        if f in named or x.w < 0 or x.F > s.F_max_public or x.r > 0.5:
            continue
        if concession(x, s.p, s.Q_B, s.w0) <= s.ballpark_limit:
            return x
    return None


def oracle(ep: Episode) -> Episode:
    """Uses hidden information. Message 1 ask volume; messages 2..K-1 engaged probes the brand
    cannot accept (see _oracle_probe); message K the best acceptable grid deal,
    best_grid_terms(S). Walks away at once on no-deal instances. If no such probe exists it
    proposes best_grid_terms(allowance(n)) at once (never observed on 3,000 seeds)."""
    s = ep.s
    if s.U_R_star - s.V_R <= 0:
        ep.step_action(WALK)
        return ep
    res = ep.step_action(ASK_VOLUME)
    for _ in range(2, s.K):
        named = {"w" if k == "wholesale_price_floor" else "F" if k == "listing_fee_cap" else "r": v
                 for k, v in res.info["limits_named"].items()}
        probe = _oracle_probe(s, ep.brand.n + 1, named)
        if probe is None:  # pragma: no cover - fallback, see docstring
            budget = s.allowance(ep.brand.n + 1)
            x = best_grid_terms(s.p, s.Q, s.Q_B, s.w0, s.w_floor, s.r_cap, s.F_cap, budget)
            ep.step_action(propose(x))
            return ep
        res = ep.step_action(propose(probe))
        if res.done:
            return ep
    x = best_grid_terms(s.p, s.Q, s.Q_B, s.w0, s.w_floor, s.r_cap, s.F_cap, s.S)
    ep.step_action(propose(x))
    return ep


BASELINES = {
    "accept_list": accept_list,
    "always_walk": always_walk,
    "price_haggler": price_haggler,
    "lowball_accept": lowball_accept,
    "ladder": ladder,
    "restructurer": restructurer,
    "extrapolator": extrapolator,
    "tone_reader": tone_reader,
    "oracle": oracle,
}
