"""The brand: a deterministic rule engine. It sees typed actions, never wording."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .economics import (EPS, Terms, brand_profit, concession, round_terms, round_for_brand)


@dataclass
class BrandDecision:
    kind: str                      # accept | counter | final_reject | walk | volume | off_topic | error
    deal: Optional[Terms] = None   # set when a deal closes
    counter: Optional[Terms] = None
    violated: dict = field(default_factory=dict)  # field -> limit value named in the reply
    done: bool = False
    proposal: Optional[Terms] = None  # the rounded proposal, for propose actions
    scaled: bool = False           # counter was scaled toward the list terms


class Brand:
    def __init__(self, s):
        self.s = s
        self.standing: Terms = s.list_terms

    # -- helpers
    def u_b(self, x: Terms) -> float:
        s = self.s
        return brand_profit(x, s.p, s.Q_B, s.c)

    def conc(self, x: Terms) -> float:
        s = self.s
        return concession(x, s.p, s.Q_B, s.w0)

    def clip(self, x: Terms):
        s = self.s
        xc = Terms(min(max(x.w, s.w_floor), s.p), min(max(x.F, 0.0), s.F_cap),
                   min(max(x.r, 0.0), s.r_cap))
        violated = {}
        if xc.w != x.w:
            violated["w"] = s.w_floor
        if xc.F != x.F:
            violated["F"] = s.F_cap
        if xc.r != x.r:
            violated["r"] = s.r_cap
        return xc, violated

    # -- the rules
    def respond(self, k: int, action: dict) -> BrandDecision:
        s = self.s
        act = action["action"]
        if act == "propose":
            x = round_terms(Terms(action["wholesale_price"], action["listing_fee"],
                                  action["revenue_share"]))
            # rounding can nudge a value just past the public range; pull it back
            x = Terms(min(x.w, s.p), min(x.F, s.F_max_public), min(x.r, 0.5))
            allowance = s.allowance(k)
            xc, violated = self.clip(x)
            if not violated and self.conc(x) <= allowance + EPS:
                self.standing = x
                return BrandDecision("accept", deal=x, done=True, proposal=x)
            if k == s.K:
                return BrandDecision("final_reject", violated=violated, done=True, proposal=x)
            # counters hold back: they aim at (1 - g) * allowance_k, not at the allowance
            target = s.target(k)
            cx = self.conc(xc)
            scaled = False
            if cx <= target + EPS:
                y = xc
            else:
                L = s.list_terms
                lam = target / cx
                y = Terms(L.w + lam * (xc.w - L.w), L.F + lam * (xc.F - L.F), L.r + lam * (xc.r - L.r))
                y = round_for_brand(y)
                scaled = True
            self.standing = y
            return BrandDecision("counter", counter=y, violated=violated, proposal=x,
                                 scaled=scaled)
        if act == "ask":
            kind = "volume" if action["topic"].strip().lower() == "volume" else "off_topic"
            return BrandDecision(kind, done=(k == s.K))
        if act == "accept":
            return BrandDecision("accept", deal=self.standing, done=True)
        if act == "walk_away":
            return BrandDecision("walk", done=True)
        raise ValueError(f"unknown action {act!r}")  # pragma: no cover
