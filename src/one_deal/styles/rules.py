"""Allowance of each style: the perceived concession the brand accepts, as a pure function.

s: StyledScenario. k: message number (1..K). n: engaged rounds including this message.
a_first / a_min: raw perceived concession C of the first / smallest engaged PROPOSAL so far,
including the current one (None before any engaged proposal). For the reciprocator the brand passes
only proposals that break no limit; anchored counts every engaged proposal. frac(n), S, beta are v4's.
"""

from __future__ import annotations


def allowance(s, k: int, n: int, a_first=None, a_min=None) -> float:
    st = s.style
    P = s.style_params
    S = s.S
    if st == "schedule":
        return s.allowance(n)
    if st == "reciprocator":
        m = 0.0
        if a_first is not None and a_first > 0:
            m = max(0.0, (a_first - a_min) / a_first)
        return S * min(1.0, P["f0"] + P["gamma"] * m)
    if st == "deadline":
        if k <= s.K - 2:
            return S * P["d_low"]
        return S * P["d_mid"] if k == s.K - 1 else S
    if st == "anchored":
        s_eff = S if a_first is None else min(S, (1.0 + P["delta"]) * max(a_first, 0.0))
        return s_eff * s.frac(n)
    if st == "impatient":
        if n <= 0:
            return 0.0
        ns = P["n_star"]
        if n <= ns:
            return S * (n / ns) ** (1.0 / s.beta)
        return S * max(0.0, 1.0 - P["decay"] * (n - ns))
    raise ValueError(f"unknown style {st!r}")
