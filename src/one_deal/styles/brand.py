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


# The reciprocator's a_min counts only proposals that break no limit (the fix for faking movement
# with a refused, near-zero-C proposal). a_first: with the strict reading ("in-limit only" for both)
# the best terms at room S are unreachable for about a quarter of reciprocator brands, because an
# in-limit first ask cannot exceed C(box corner) and m = 1 - C_final / a_first is then <= 0 whenever
# the box corner costs less than about 2 S. So a_first counts every engaged proposal by default.
# Set True for the strict reading (tests/test_styles_reciprocator_fix.py shows its cost).
RECIPROCATOR_FIRST_IN_LIMIT_ONLY = False


class StyledBrand(Brand):
    def __init__(self, s):
        super().__init__(s)
        self.a_first = None   # raw C of the first engaged proposal
        self.a_min = None     # smallest raw C of any engaged proposal so far
        # reciprocator only: the same two numbers over engaged proposals that break NO limit. A
        # proposal that breaks a limit is handled as in v4 but never sets or lowers them, so a
        # "movement" always has stakes: an in-limit ask below the allowance is a binding deal.
        self.r_first = None
        self.r_min = None

    def _r_first(self):
        return self.r_first if RECIPROCATOR_FIRST_IN_LIMIT_ONLY else self.a_first

    def allow(self, k: int, n: int) -> float:
        """The allowance now (state as of after the current engaged proposal was recorded)."""
        if self.s.style == "reciprocator":
            first = self._r_first()
            return max(0.0, allowance(self.s, k, n, first, self.r_min if self.r_min is not None else first))
        return max(0.0, allowance(self.s, k, n, self.a_first, self.a_min))

    def peek(self, k: int, n: int, a_cand: float, in_limit: bool = True) -> float:
        """Allowance a candidate engaged proposal with raw C = a_cand would face at message k and
        engaged round n, without changing any state. in_limit: it breaks no limit (matters for the
        reciprocator only)."""
        if self.s.style == "reciprocator":
            first = self._r_first()
            if first is None and (in_limit or not RECIPROCATOR_FIRST_IN_LIMIT_ONLY):
                first = a_cand
            low = self.r_min
            if in_limit:
                low = a_cand if low is None else min(low, a_cand)
            return max(0.0, allowance(self.s, k, n, first, low if low is not None else first))
        a_first, a_min = self.a_first, self.a_min
        first = a_first if a_first is not None else a_cand
        low = a_cand if a_min is None else min(a_min, a_cand)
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
        if not violated:
            if self.r_first is None:
                self.r_first = cx_raw
            self.r_min = cx_raw if self.r_min is None else min(self.r_min, cx_raw)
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
