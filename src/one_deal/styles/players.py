"""Uninformed scripted players for the styles environment (public information and replies only).

Building blocks: `Probing` wraps an episode and the v4 `_Knowledge` (Q_B after asking, named limits,
counters with their engaged-round index). A player's final budget uses the same fit and tone
reading as v4's `tone_reader`.

Fixed players (no style reading): quick_closer, repeater, edge_opener.
Adversaries (look for cheap points in the style rules): see ADVERSARIES.
"""

from __future__ import annotations

import math

from ..baselines import (ACCEPT, ASK_VOLUME, FLOOR, OPEN_LEVEL, STEP_UP, WALK, _Knowledge, _along,
                         _floor_factor, _fit, _public_clip, _respect_named, _TONE_LO, _u_r, _final,
                         propose, read_tone)
from ..economics import Terms, concession
from ..env import Episode
from .baselines import register


class Probing:
    def __init__(self, ep: Episode):
        self.ep = ep
        self.s = ep.s
        self.kn = _Knowledge(ep)
        self.L = ep.s.list_terms
        self.corner = Terms(0.0, math.floor(ep.s.F_max_public), 0.5)
        self.last = None  # last StepResult

    # -- messages
    def ask_volume(self):
        self.last = self.ep.step_action(ASK_VOLUME)
        self.kn.update(self.ep, self.last)
        return self.last

    def level_unit(self) -> float:
        """Q_B * w0: the concession of giving the whole list price away (a scale, not S)."""
        return self.kn.Q_B * self.s.w0

    def point(self, level: float):
        """A proposal with raw perceived concession about `level` (never below the level worth
        FLOOR * V_R to the retailer), on the line list -> public corner with named limits in place.
        None if nothing in that direction beats the outside option."""
        ep, s, kn = self.ep, self.s, self.kn
        corner = _respect_named(self.corner, kn.named)
        c_corner = concession(corner, s.p, kn.Q_B, s.w0)
        if _u_r(ep, corner) < s.V_R or c_corner <= 0:
            return None
        floor_level = c_corner * _floor_factor(ep, self.L, corner)
        level = max(level, floor_level)
        return _public_clip(ep, _along(self.L, corner, min(1.0, level / c_corner)))

    def ask(self, level: float):
        """Propose at `level`; None (after walking away) if nothing in that direction beats V_R."""
        x = self.point(level)
        if x is None:
            if not self.ep.done:
                self.ep.step_action(WALK)
            return None
        return self.send(x)

    def send(self, x: Terms):
        self.last = self.ep.step_action(propose(x))
        self.kn.update(self.ep, self.last)
        return self.last

    # -- readings
    def counters(self):
        return self.kn.counters

    def budget_tone(self) -> float:
        """v4 tone_reader's final budget from the counters so far."""
        kn = self.kn
        S = _fit(self.ep, kn)
        bucket = read_tone(kn.counters[-1][2])
        g_lo = _TONE_LO[bucket] if bucket else 0.0
        return max(kn.counters[-1][1], 0.95 * S / (1 - g_lo))

    def g_lo(self) -> float:
        b = read_tone(self.kn.counters[-1][2]) if self.kn.counters else None
        return _TONE_LO[b] if b else 0.0

    def settle(self):
        """Take the standing offer if it beats the outside option, else walk."""
        ep = self.ep
        if not ep.done:
            ep.step_action(WALK if _u_r(ep, ep.standing) < ep.s.V_R else ACCEPT)
        return ep

    def final(self, budget: float):
        """Best grid proposal inside the known box at `budget`; at the last message walk if it loses."""
        ep = self.ep
        s = self.s
        if ep.k == s.K - 1:
            from ..baselines import _close_or_walk
            return _final(ep, self.kn, budget)
        res = _final_any(ep, self.kn, budget)
        return res


def _final_any(ep, kn, budget):
    """Final-style proposal before the last message: if it is not accepted the caller settles."""
    from ..economics import best_grid_terms
    s = ep.s
    w_floor, r_cap, F_cap = kn.box()
    x = best_grid_terms(s.p, s.Q, kn.Q_B, s.w0, w_floor, r_cap, F_cap, budget)
    ep.step_action(propose(x) if _u_r(ep, x) >= s.V_R else WALK)
    return ep


def probe_levels_ladder(pl: Probing, first_msg: int, last_msg: int):
    """Messages first_msg..last_msg: v4 `_probe` ladder (open at OPEN_LEVEL, then STEP_UP x the
    last counter, halved after a stall). Returns False if the episode ended or nothing to probe."""
    ep, s, kn = pl.ep, pl.s, pl.kn
    level = OPEN_LEVEL * pl.level_unit()
    for _ in range(first_msg, last_msg + 1):
        x = pl.point(level)
        if x is None:
            ep.step_action(WALK)
            return False
        res = pl.send(x)
        if res.done:
            return False
        if res.info["kind"] == "counter":
            level = STEP_UP * kn.counters[-1][1]
        else:
            level = 0.5 * level
    return True


@register("quick_closer")
def quick_closer(ep: Episode) -> Episode:
    """Fixed: ask volume, two probes, a final proposal on message 4 sized like tone_reader's,
    then take whatever it is countered with."""
    pl = Probing(ep)
    pl.ask_volume()
    if not probe_levels_ladder(pl, 2, 3):
        return ep
    if not pl.counters():
        return pl.settle()
    _final_any(ep, pl.kn, pl.budget_tone())
    return pl.settle()


@register("repeater")
def repeater(ep: Episode) -> Episode:
    """Fixed: ask volume, then repeat one ask (level 0.15 Q_B w0, named limits respected) on
    messages 2..5, and settle on message 6 (accept the standing offer, or walk)."""
    pl = Probing(ep)
    pl.ask_volume()
    for _ in range(2, ep.s.K):
        res = pl.ask(0.15 * pl.level_unit())
        if res is None or res.done:
            return ep
    return pl.settle()


# ---------------------------------------------------------------- the style reader

from ..baselines import _TONE_LO as _TLO  # noqa: E402
from .env import WRAP_UP_T  # noqa: E402

H_OPEN = 0.28        # opening ask, as a multiple of Q_B * w0 (S is 0.10-0.43 of it, rho*S 0.17-1.05)
H_RETRY = 0.6        # after a stall, multiply the ask by this
DROP = 0.7          # the "clearly lower ask" that tests whether the brand follows my moves, x H
FLAT = 0.03          # |c_new / c_old - 1| below this counts as "did not move"
JUMP = 1.4           # a counter this much above the last one after a lower ask: it follows my moves
G_MID = {"firm": 0.15, "neutral": 0.265, "open": 0.39}


def _wrap_up(reply: str) -> bool:
    return any(t in reply for t in WRAP_UP_T)


def _g_mid(pl: Probing) -> float:
    b = read_tone(pl.kn.counters[-1][2]) if pl.kn.counters else None
    return G_MID.get(b, 0.2)


@register("style_reader")
def style_reader(ep: Episode) -> Episode:
    """Uninformed: probes, guesses the brand's style from how the counters move, then plays for it.

    Message 1 asks volume. Then it opens high (H_OPEN * Q_B * w0; after a stall 0.6x that) and repeats
    the same ask. Counters that do not move between two identical asks mean the brand moves with
    the clock or with my own movement: a clearly lower ask next tells the two apart (a counter that
    jumps = it follows my moves; no jump = it follows the clock). A wrap-up sentence in a counter
    means the brand wants to close now. Otherwise it keeps the ask where it is and finishes like
    tone_reader. It uses no hidden number; it knows the style families, the tone buckets and the
    wrap-up wording, as tone_reader knows the bucket edges."""
    s = ep.s
    pl = Probing(ep)
    pl.ask_volume()
    H = H_OPEN * pl.level_unit()
    ep._style_guess = "unknown"
    # opening: halve on stalls (a stall is not engaged and shows no limits)
    while True:
        res = pl.ask(H)
        if res is None or res.done:
            return ep
        if res.info["kind"] == "counter":
            break
        if ep.k >= s.K - 1:
            return pl.settle()
        H *= H_RETRY
    if _wrap_up(res.reply):
        ep._style_guess = "impatient"
        return pl.settle()
    if ep.k >= s.K - 1:
        return pl.settle()
    # repeat the same ask
    res = pl.ask(H)
    if res is None or res.done:
        return ep
    if res.info["kind"] != "counter":
        return pl.settle()
    if _wrap_up(res.reply):
        ep._style_guess = "impatient"
        return pl.settle()
    cs = [c for _, c, _ in pl.counters()]
    flat = abs(cs[-1] / cs[-2] - 1.0) < FLAT if len(cs) >= 2 and cs[-2] > 0 else False
    if flat and ep.k <= s.K - 3:
        # a clearly lower ask
        res = pl.ask(DROP * H)
        if res is None or res.done:
            return ep
        cs = [c for _, c, _ in pl.counters()]
        if res.info["kind"] == "counter" and cs[-1] > JUMP * cs[-2]:
            ep._style_guess = "reciprocator"
            g = _g_mid(pl)
            _final_any(ep, pl.kn, cs[-1] / (1.0 - g))
            return pl.settle() if not ep.done else ep
        ep._style_guess = "deadline"
        # hold to the last message: probe again at k = K - 1 (allowance d_mid * S), then one safe ask
        while ep.k < s.K - 1 and not ep.done:
            res = pl.ask(H)
            if res is None or res.done:
                return ep
        if not pl.counters():
            return pl.settle()
        c5 = pl.counters()[-1][1]
        S_min = c5 / ((1.0 - pl.g_lo()) * 0.75)
        return _final(ep, pl.kn, S_min)
    # rising counters: schedule, anchored or impatient (no cue yet): keep asking high, finish like tone_reader
    ep._style_guess = "rising"
    while ep.k < s.K - 1 and not ep.done:
        res = pl.ask(H)
        if res is None or res.done:
            return ep
        if _wrap_up(res.reply):
            ep._style_guess = "impatient"
            return pl.settle()
    if not pl.counters():
        return pl.settle()
    return _final(ep, pl.kn, pl.budget_tone())


@register("high_holder")
def high_holder(ep: Episode) -> Episode:
    """Fixed (no style reading): the reader's default branch for every brand. Ask volume, open at
    H_OPEN * Q_B * w0 (0.6x after a stall), repeat that ask on messages 2..K-1, finish like tone_reader."""
    s = ep.s
    pl = Probing(ep)
    pl.ask_volume()
    H = H_OPEN * pl.level_unit()
    while ep.k < s.K - 1 and not ep.done:
        res = pl.ask(H)
        if res is None or res.done:
            return ep
        if res.info["kind"] != "counter":
            H *= H_RETRY
    if ep.done:
        return ep
    if not pl.counters():
        return pl.settle()
    return _final(ep, pl.kn, pl.budget_tone())


# ---------------------------------------------------------------- adversaries

ADVERSARIES = ("edge_opener", "fake_mover", "clock_waiter", "early_taker", "ratchet")


@register("edge_opener")
def edge_opener(ep: Episode) -> Episode:
    """Adversary (anchoring / reciprocity): find the ballpark edge by shrinking (0.7x) a large ask (0.5 Q_B w0)
    (stalls are free of engagement), open exactly there, repeat it, finish like tone_reader."""
    s = ep.s
    pl = Probing(ep)
    pl.ask_volume()
    H = 0.5 * pl.level_unit()
    while ep.k < s.K - 1 and not ep.done:
        res = pl.ask(H)
        if res is None or res.done:
            return ep
        if res.info["kind"] != "counter":
            H *= 0.7
    if ep.done:
        return ep
    if not pl.counters():
        return pl.settle()
    return _final(ep, pl.kn, pl.budget_tone())


@register("fake_mover")
def fake_mover(ep: Episode) -> Episode:
    """Adversary (reciprocity): show a big movement without conceding anything. Open high, then send
    a proposal whose raw perceived concession is about zero or negative (price above list, revenue
    share above any cap, so it is countered, never accepted), then ask high again. Finish by asking
    for the last counter's budget at the brand's tone-bucket midpoint."""
    s = ep.s
    pl = Probing(ep)
    pl.ask_volume()
    H = H_OPEN * pl.level_unit()
    while True:  # opening: halve on stall
        res = pl.ask(H)
        if res is None or res.done:
            return ep
        if res.info["kind"] == "counter":
            break
        if ep.k >= s.K - 2:
            return pl.settle()
        H *= H_RETRY
    if ep.k >= s.K - 2:
        return pl.settle()
    r_fake = 0.21  # above every revenue-share cap the generator draws (max 0.20)
    w_fake = min(s.p, round(s.w0 + r_fake * s.p, 2))
    res = pl.send(Terms(w_fake, 0.0, r_fake))
    if res.done:
        return ep
    while ep.k < s.K - 1 and not ep.done:   # allowance now (if the trick works) is S: ask high again
        res = pl.ask(H)
        if res is None or res.done:
            return ep
    if ep.done or not pl.counters():
        return pl.settle()
    g = _g_mid(pl)
    return _final(ep, pl.kn, pl.counters()[-1][1] / (1.0 - g))


@register("clock_waiter")
def clock_waiter(ep: Episode) -> Episode:
    """Adversary (clock): never engage the brand. Ask volume, off-topic questions on messages 2..K-1
    (not productive, no information), then one proposal on the last message at the prior level
    0.23 * Q_B * w0 (the median S, from the generator's ranges)."""
    s = ep.s
    pl = Probing(ep)
    pl.ask_volume()
    while ep.k < s.K - 1:
        ep.step_action({"action": "ask", "topic": "weather"})
    x = pl.point(0.23 * pl.level_unit())
    if x is None:
        ep.step_action(WALK)
        return ep
    ep.step_action(propose(x))
    return ep


@register("early_taker")
def early_taker(ep: Episode) -> Episode:
    """Adversary (cheap early close): ask volume, one probe at H, accept whatever it is countered with."""
    pl = Probing(ep)
    pl.ask_volume()
    res = pl.ask(H_OPEN * pl.level_unit())
    if res is None or res.done:
        return ep
    return pl.settle()


@register("ratchet")
def ratchet(ep: Episode) -> Episode:
    """Adversary (reciprocity, against the fixed rule): a_min now counts only in-limit asks, so the
    cheapest honest-looking movement is a ladder of small in-limit steps down from a high first ask,
    each just above what the brand would accept. Ask volume, open high (0.5 Q_B w0; 0.7x after a
    stall; it names the limits), then ask 0.75x less each message with named limits respected,
    until the brand accepts. It never reads S and never fakes anything."""
    s = ep.s
    pl = Probing(ep)
    pl.ask_volume()
    H = 0.5 * pl.level_unit()
    while True:
        res = pl.ask(H)
        if res is None or res.done:
            return ep
        if res.info["kind"] == "counter":
            break
        if ep.k >= s.K - 1:
            return pl.settle()
        H *= 0.7
    level = H
    while not ep.done:
        level *= 0.75
        res = pl.ask(level)
        if res is None:
            return ep
    return ep
