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

from .economics import Terms, best_grid_terms, concession, retailer_profit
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
        if res.info["kind"] == "counter":
            last_counter = _terms(res.info["standing_offer"])
            if _u_r(ep, last_counter) - _u_r(ep, L) < 1.0:
                # counter is (almost) the list terms: no direction to scale, ask again
                x = _public_clip(ep, _along(L, x, max(1.0, _floor_factor(ep, L, x))))
            else:
                f = max(STEP_UP, _floor_factor(ep, L, last_counter))
                x = _public_clip(ep, _along(L, last_counter, f))
        else:  # stall: halve the distance from list, but not below the floor
            f = max(0.5, min(1.0, _floor_factor(ep, L, x)))
            x = _public_clip(ep, _along(L, x, f))
    if last_counter is None:
        return _close_or_walk(ep, ACCEPT, ep.standing)
    lim = res.info["limits_named"]
    y = _along(L, last_counter, FINAL_PUSH)
    y = Terms(max(y.w, lim.get("wholesale_price_floor", 0.0)),
              min(y.F, lim.get("listing_fee_cap", math.inf)),
              min(y.r, lim.get("revenue_share_cap", math.inf)))
    y = _public_clip(ep, y)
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
    corner = Terms(0.0, math.floor(s.F_max_public), 0.5)
    c_corner = concession(corner, s.p, kn.Q_B, s.w0)
    floor_level = c_corner * _floor_factor(ep, L, corner)  # C where U_R = FLOOR * V_R
    level = max(OPEN_LEVEL * kn.Q_B * s.w0, floor_level)
    for _ in range(2, s.K):
        x = _public_clip(ep, _along(L, corner, min(1.0, level / c_corner)))
        res = ep.step_action(propose(x))
        if res.done:
            return None
        kn.update(ep, res)
        if res.info["kind"] == "counter":
            level = max(STEP_UP * kn.counters[-1][1], OPEN_LEVEL * kn.Q_B * s.w0, floor_level)
        else:
            level = max(0.5 * level, floor_level)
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


def oracle(ep: Episode) -> Episode:
    """Uses hidden information. Message 1 ask volume; messages 2..K-1 a price-only probe at
    raw C = 1.2*S (inside the ballpark, above every allowance before K); message K the best
    acceptable grid deal, best_grid_terms(S). Walks away at once on no-deal instances."""
    s = ep.s
    if s.U_R_star - s.V_R <= 0:
        ep.step_action(WALK)
        return ep
    ep.step_action(ASK_VOLUME)
    probe = Terms(round(s.w0 - 1.2 * s.S / s.Q_B, 2), 0.0, 0.0)
    for _ in range(2, s.K):
        if ep.step_action(propose(probe)).done:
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
