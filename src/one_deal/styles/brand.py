"""Styled brand: v4's rule engine with the allowance replaced by the style's rule.

Everything else (ballpark stall, limits named once, repeated-limit rule, counters aiming at
(1 - g) * allowance, volume question, accept, walk) is v4's code path: non-proposal actions are
delegated to the v4 Brand, and the proposal branch below is v4's `respond` line for line with the
allowance and target taken from rules.allowance.
"""

from __future__ import annotations

from ..brand import Brand, BrandDecision
from ..economics import EPS, Terms, round_for_brand, round_terms
from .rules import allowance


class StyledBrand(Brand):
    def __init__(self, s):
        super().__init__(s)
        self.a_first = None   # raw C of the first engaged proposal
        self.a_min = None     # smallest raw C of any engaged proposal so far

    def allow(self, k: int, n: int) -> float:
        """The allowance now (state as of after the current engaged proposal was recorded)."""
        return max(0.0, allowance(self.s, k, n, self.a_first, self.a_min))

    def peek(self, k: int, n: int, a_cand: float) -> float:
        """Allowance a candidate engaged proposal with raw C = a_cand would face at message k and
        engaged round n, without changing any state."""
        first = self.a_first if self.a_first is not None else a_cand
        low = a_cand if self.a_min is None else min(self.a_min, a_cand)
        return max(0.0, allowance(self.s, k, n, first, low))

    def respond(self, k: int, action: dict) -> BrandDecision:
        if action["action"] != "propose":
            return super().respond(k, action)
        s = self.s
        x = round_terms(Terms(action["wholesale_price"], action["listing_fee"], action["revenue_share"]))
        x = Terms(min(x.w, s.p), min(x.F, s.F_max_public), min(x.r, 0.5))
        cx_raw = self.conc(x)
        if cx_raw > s.ballpark_limit:
            return BrandDecision("stall", proposal=x, done=(k == s.K))
        xc, violated = self.clip(x)
        repeated = {f: v for f, v in violated.items() if f in self.named}
        if repeated:
            new = {f: v for f, v in violated.items() if f not in self.named}
            self.named.update(new)
            return BrandDecision("repeated_limit", violated=new, repeated=repeated,
                                 proposal=x, done=(k == s.K))
        self.n += 1
        if self.a_first is None:
            self.a_first = cx_raw
        self.a_min = cx_raw if self.a_min is None else min(self.a_min, cx_raw)
        allow = self.allow(k, self.n)
        if not violated and cx_raw <= allow + EPS:
            self.standing = x
            return BrandDecision("accept", deal=x, done=True, proposal=x, engaged=True)
        self.named.update(violated)
        if k == s.K:
            return BrandDecision("final_reject", violated=violated, done=True, proposal=x, engaged=True)
        target = (1.0 - s.holdback) * allow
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
        return BrandDecision("counter", counter=y, violated=violated, proposal=x, scaled=scaled,
                             engaged=True)
