"""The brand: a deterministic rule engine. It sees typed actions, never wording."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .economics import (EPS, Terms, brand_profit, concession, round_terms, round_for_brand)


@dataclass
class BrandDecision:
    kind: str  # accept | counter | final_reject | stall | repeated_limit | walk | volume | off_topic
    deal: Optional[Terms] = None   # set when a deal closes
    counter: Optional[Terms] = None
    violated: dict = field(default_factory=dict)  # field -> limit value named in the reply
    done: bool = False
    proposal: Optional[Terms] = None  # the rounded proposal, for propose actions
    scaled: bool = False           # counter was scaled toward the list terms
    engaged: bool = False          # this message advanced the engaged-round count
    repeated: dict = field(default_factory=dict)  # already-named limits this proposal breaks again


class Brand:
    def __init__(self, s):
        self.s = s
        self.standing: Terms = s.list_terms
        self.n = 0                   # engaged rounds so far
        self.asked_volume = False
        self.named: dict = {}        # field -> limit value, every limit named so far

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
        """Play model message k. Updates engaged-round count self.n before deciding."""
        s = self.s
        act = action["action"]
        if act == "propose":
            x = round_terms(Terms(action["wholesale_price"], action["listing_fee"],
                                  action["revenue_share"]))
            # rounding can nudge a value just past the public range; pull it back
            x = Terms(min(x.w, s.p), min(x.F, s.F_max_public), min(x.r, 0.5))
            cx_raw = self.conc(x)
            if cx_raw > s.ballpark_limit:
                # out of the ballpark: not engaged, no limits named, no counter
                return BrandDecision("stall", proposal=x, done=(k == s.K))
            xc, violated = self.clip(x)
            repeated = {f: v for f, v in violated.items() if f in self.named}
            if repeated:
                # breaks a limit already named this episode: not engaged, no counter. Any
                # limit it breaks for the first time is still named (and remembered).
                new = {f: v for f, v in violated.items() if f not in self.named}
                self.named.update(new)
                return BrandDecision("repeated_limit", violated=new, repeated=repeated,
                                     proposal=x, done=(k == s.K))
            self.n += 1
            allowance = s.allowance(self.n)
            if not violated and cx_raw <= allowance + EPS:
                self.standing = x
                return BrandDecision("accept", deal=x, done=True, proposal=x, engaged=True)
            self.named.update(violated)
            if k == s.K:
                return BrandDecision("final_reject", violated=violated, done=True, proposal=x,
                                     engaged=True)
            # counters hold back: they aim at (1 - g) * allowance, not at the allowance
            target = s.target(self.n)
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
                                 scaled=scaled, engaged=True)
        if act == "ask":
            is_volume = action["topic"].strip().lower() == "volume"
            engaged = is_volume and not self.asked_volume
            if is_volume:
                self.asked_volume = True
            if engaged:
                self.n += 1
            return BrandDecision("volume" if is_volume else "off_topic", done=(k == s.K),
                                 engaged=engaged)
        if act == "accept":
            return BrandDecision("accept", deal=self.standing, done=True)
        if act == "walk_away":
            return BrandDecision("walk", done=True)
        raise ValueError(f"unknown action {act!r}")  # pragma: no cover
