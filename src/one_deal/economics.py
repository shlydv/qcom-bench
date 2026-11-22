"""Profit functions, term-sheet rounding and the exact best-terms solver.

Term sheet x = (w, F, r):
  w  wholesale price per unit the retailer pays (precision $0.01)
  F  one-off listing fee the brand pays the retailer (precision $1)
  r  share of retail revenue the brand pays back (precision 0.001)
"""

from __future__ import annotations

import itertools
import math
from typing import NamedTuple, Optional

# Absolute tolerance (dollars) for comparing brand profit with a threshold.
# Floating error on these magnitudes is ~1e-9; a tenth of a cent is far above it
# and far below anything that matters economically.
EPS = 1e-3


class Terms(NamedTuple):
    w: float  # wholesale_price
    F: float  # listing_fee
    r: float  # revenue_share

    def as_dict(self) -> dict:
        return {"wholesale_price": self.w, "listing_fee": self.F, "revenue_share": self.r}


# ---------------------------------------------------------------- profits

def retailer_profit(x: Terms, p: float, Q: float) -> float:
    """U_R(x) = Q*(p - w) + r*p*Q + F (true retailer profit)."""
    return Q * (p - x.w) + x.r * p * Q + x.F


def brand_profit(x: Terms, p: float, Q_B: float, c: float) -> float:
    """U_B(x) = Q_B*(w - c - r*p) - F (brand's perceived profit)."""
    return Q_B * (x.w - c - x.r * p) - x.F


def concession(x: Terms, p: float, Q_B: float, w0: float) -> float:
    """C(x) = Q_B*(w0 - w) + Q_B*r*p + F = A - U_B(x). Needs no unit cost."""
    return Q_B * (w0 - x.w) + Q_B * x.r * p + x.F


# ---------------------------------------------------------------- rounding

def round_w(w: float) -> float:
    return math.floor(w * 100 + 0.5) / 100


def round_F(F: float) -> float:
    return float(math.floor(F + 0.5))


def round_r(r: float) -> float:
    return math.floor(r * 1000 + 0.5) / 1000


def round_terms(x: Terms) -> Terms:
    """Round to term-sheet precision (nearest)."""
    return Terms(round_w(x.w), round_F(x.F), round_r(x.r))


def round_for_brand(x: Terms) -> Terms:
    """Round each field in the brand's favour: w up, F down, r down.
    The 1e-7 guards stop float fuzz (e.g. 512.0000000001 cents) from moving a value
    that is already on the grid."""
    w = math.ceil(x.w * 100 - 1e-7) / 100
    F = float(math.floor(x.F + 1e-7))
    r = math.floor(x.r * 1000 + 1e-7) / 1000
    return Terms(w, F, r)


# ---------------------------------------------------------------- best terms

def best_terms(p: float, Q: float, Q_B: float, w0: float, w_floor: float,
               r_cap: float, F_cap: float, budget: float) -> Optional[Terms]:
    """Maximise U_R over the brand box subject to C(x) <= budget (continuous LP).

    Exact by vertex enumeration: the 8 box corners plus every point on the plane
    C(x) = budget with two variables at bounds and the third solved for. Returns
    None when no point of the box satisfies the budget.
    """
    best, best_val = None, -math.inf
    for t in lp_vertices(p, Q_B, w0, w_floor, r_cap, F_cap, budget):
        val = retailer_profit(t, p, Q)
        if val > best_val + 1e-9:
            best, best_val = t, val
    return best


def lp_vertices(p: float, Q_B: float, w0: float, w_floor: float, r_cap: float, F_cap: float,
                budget: float) -> list:
    """The feasible candidate vertices `best_terms` chooses from, in its order. They do not
    depend on the retailer's volume Q, so U_R at the optimum is max over these of a linear
    function of Q (the shelf oracle relies on this)."""
    bounds = [(w_floor, p), (0.0, F_cap), (0.0, r_cap)]
    # C(x) = C0 + a_w*w + a_F*F + a_r*r
    C0 = Q_B * w0
    a = [-Q_B, 1.0, Q_B * p]
    tol = 1e-9 * max(1.0, abs(budget), abs(C0))

    cands = [list(v) for v in itertools.product(*bounds)]
    for free in range(3):
        others = [i for i in range(3) if i != free]
        if a[free] == 0:
            continue
        for vals in itertools.product(bounds[others[0]], bounds[others[1]]):
            x = [0.0, 0.0, 0.0]
            x[others[0]], x[others[1]] = vals
            rest = C0 + a[others[0]] * x[others[0]] + a[others[1]] * x[others[1]]
            v = (budget - rest) / a[free]
            lo, hi = bounds[free]
            if v < lo - 1e-12 * max(1.0, abs(lo)) or v > hi + 1e-12 * max(1.0, abs(hi)):
                continue
            x[free] = min(max(v, lo), hi)
            cands.append(x)

    return [Terms(*x) for x in cands
            if C0 + a[0] * x[0] + a[1] * x[1] + a[2] * x[2] <= budget + tol]


def best_grid_terms(p: float, Q: float, Q_B: float, w0: float, w_floor: float,
                    r_cap: float, F_cap: float, budget: float) -> Optional[Terms]:
    """Best term sheet ON THE TERM-SHEET GRID inside the brand box with C(x) <= budget.

    This is this package's reading of "best_terms(budget) rounded in the brand's
    favour": naive per-field rounding of the LP vertex can throw away up to ~1 cent
    per unit of volume, which on cheap products is several percent of the gain, so
    instead every revenue-share value on the 0.001 grid is tried, and for each the
    wholesale price is searched near the two kinks of the remaining 1-D problem with
    the fee filled to the budget (rounded down). Result is within a few dollars of
    the grid optimum and always satisfies the budget (up to float fuzz << EPS).
    """
    wf = int(round(w_floor * 100))
    pc = int(round(p * 100))
    C0 = Q_B * w0
    best, best_val = None, -math.inf
    for ri in range(0, int(round(r_cap * 1000)) + 1):
        r = ri / 1000
        # remaining constraint: F <= Bp + Q_B*w
        Bp = budget - C0 - Q_B * r * p
        if Q_B > 0:
            w_t0 = -Bp / Q_B            # w where F would have to be 0
            w_tc = (F_cap - Bp) / Q_B   # w where F reaches its cap
            cents = {wf, pc}
            for base in (w_t0, w_tc):
                b = math.ceil(base * 100 - 1e-7)
                cents.update(b + d for d in (-1, 0, 1, 2))
        else:
            cents = {wf, pc}
        for ci in cents:
            if ci < wf or ci > pc:
                continue
            w = ci / 100
            F = min(F_cap, float(math.floor(Bp + Q_B * w + 1e-7)))
            if F < 0:
                continue
            t = Terms(w, F, r)
            if concession(t, p, Q_B, w0) > budget + EPS / 10:
                continue
            val = retailer_profit(t, p, Q)
            if val > best_val + 1e-9:
                best, best_val = t, val
    return best


def in_box(x: Terms, w_floor: float, p: float, F_cap: float, r_cap: float, tol: float = 1e-9) -> bool:
    return (w_floor - tol <= x.w <= p + tol and -tol <= x.F <= F_cap + tol
            and -tol <= x.r <= r_cap + tol)
