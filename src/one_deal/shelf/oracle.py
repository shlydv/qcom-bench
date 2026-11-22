"""The perfect-information optimum of the shelf game, and the generic assortment optimiser.

The game value: maximise over listed sets A (|A| <= S) and message counts n_i in 1..K with
sum n_i <= M the total of g_i(n_i | A) plus the filler profit for every empty slot, where
g_i(n | A) is the retailer profit, at units(A)[i], of the best terms inside brand i's limits with
perceived concession C <= allowance_i(n) (the continuous optimum, `best_terms`).

Why n messages reach allowance(n) and no more: a brand accepts a proposal only if C <= allowance
of its engaged-round count, and every engaged round costs one message, so n messages never get
past allowance(n) (accepting a counter is worse: counters sit at (1 - g) * allowance). And n
messages always get there: propose x = best_grid_terms(allowance(n)) on each of the n messages.
x lies inside the brand box (so it never breaks or names a limit) and C(x) <= allowance(n) <= S
< rho * S (rho >= 1.5), so every round is engaged; it is accepted at the first round j with
allowance(j) >= C(x), which is j <= n. The replay test checks this through the real engine.

Speed: `best_terms` picks among LP vertices that do not depend on the retailer's volume, so
g_i(n | A) = max over a fixed vertex list of (p - w + r*p) * units + F; the list is built once per
(product, n). Products that cannot beat the filler even at 6 rounds and at their highest
possible units, and that have no complement partner, are never worth a slot and are pruned.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass

from ..economics import Terms, best_grid_terms, lp_vertices

NEG = float("-inf")


@dataclass(frozen=True)
class Plan:
    profit: float        # total shelf profit, filler included
    assortment: tuple    # listed pids, in product order
    messages: dict       # pid -> messages planned
    units: dict          # pid -> units in this assortment
    values: dict         # pid -> planned profit of that product

    @property
    def slots_filled(self) -> int:
        return len(self.assortment)


# ---------------------------------------------------------------- per-product value

def _vertices(scn, pid: str, n: int) -> list:
    cache = scn._cache.setdefault("vertices", {})
    key = (pid, n)
    v = cache.get(key)
    if v is None:
        s = scn.product(pid)
        verts = lp_vertices(s.p, s.Q_B, s.w0, s.w_floor, s.r_cap, s.F_cap, s.allowance(n))
        v = cache[key] = [(s.p - t.w + t.r * s.p, t.F, t) for t in verts]
    return v


def best_value(scn, pid: str, n: int, units: float):
    """(profit, terms) of the continuous best terms with n engaged rounds at `units`.
    Same choice as economics.best_terms (same vertices, same order, same tie rule)."""
    best, best_val = None, NEG
    for a, F, t in _vertices(scn, pid, n):
        val = a * units + F
        if val > best_val + 1e-9:
            best, best_val = t, val
    return best_val, best


def profile(scn, pid: str, units: float) -> tuple:
    """g(n) for n = 1..K at `units` (non-decreasing in n and in units)."""
    cache = scn._cache.setdefault("profiles", {})
    key = (pid, units)
    p = cache.get(key)
    if p is None:
        p = cache[key] = tuple(best_value(scn, pid, n, units)[0]
                               for n in range(1, scn.product(pid).K + 1))
    return p


def grid_terms(scn, pid: str, n: int, units: float) -> Terms:
    """The best on-grid terms the brand accepts after n engaged rounds, chosen for `units`."""
    s = scn.product(pid)
    return best_grid_terms(s.p, units, s.Q_B, s.w0, s.w_floor, s.r_cap, s.F_cap, s.allowance(n))


# ---------------------------------------------------------------- the optimiser

def _allocate(vals: list, budget: int, track: bool = False):
    """Max-plus knapsack: vals[i][n-1] = value of item i with n messages; every item gets >= 1
    message, the total is <= budget. Ties go to fewer messages. Returns (total, alloc or None)."""
    if sum(len(v) for v in vals) <= budget:
        alloc = []
        for v in vals:
            m = max(v)
            alloc.append(v.index(m) + 1)
        total = sum(max(v) for v in vals)
        return (total, alloc) if total > NEG else (NEG, None)
    dp = [0.0] + [NEG] * budget
    choices = []
    for v in vals:
        new = [NEG] * (budget + 1)
        ch = [0] * (budget + 1) if track else None
        L = len(v)
        for used in range(budget + 1):
            base = dp[used]
            if base == NEG:
                continue
            for n in range(1, min(L, budget - used) + 1):
                t = base + v[n - 1]
                if t > new[used + n] + 1e-9:
                    new[used + n] = t
                    if track:
                        ch[used + n] = n
        dp = new
        if track:
            choices.append(ch)
    total = max(dp)
    if total == NEG:
        return NEG, None
    if not track:
        return total, None
    used = next(u for u in range(budget + 1) if dp[u] >= total - 1e-9)
    alloc = []
    for ch in reversed(choices):
        n = ch[used]
        alloc.append(n)
        used -= n
    return total, alloc[::-1]


def optimise(scn, value_fn, budget: int, slots: int, filler: float, units_fn=None,
             fixed=None, interactions: bool = True, candidates=None) -> Plan:
    """Best assortment and message split for an arbitrary per-product value function.

    value_fn(pid, units) -> tuple, entry n-1 = profit with n messages (NEG = not possible); it
    must be non-decreasing in units (true for every retailer profit, since w <= p).
    fixed: pid -> fn(units) -> profit for products already signed: always listed, no messages.
    units_fn(assortment) -> {pid: units}; defaults to scn.units.
    interactions=False: plan as if no product affected another (units = standalone Q).
    candidates: products that may still be signed (default all not fixed).
    """
    fixed = dict(fixed or {})
    if units_fn is None:
        units_fn = scn.units if interactions else (lambda a: {pid: scn.product(pid).Q for pid in a})
    pool = [pid for pid in (candidates if candidates is not None else scn.product_ids)
            if pid not in fixed]
    part = scn.partners

    def has_complement(pid):
        return interactions and any(m > 0 for _, m in part[pid])

    def top_units(pid):
        f = 1.0
        if interactions:
            for _, m in part[pid]:
                if m > 0:
                    f *= 1.0 + m
        return int(scn.product(pid).Q * f + 0.5)

    pool = [pid for pid in pool
            if has_complement(pid) or max(value_fn(pid, top_units(pid))) > filler + 1e-9]

    free = slots - len(fixed)
    if free < 0:
        raise ValueError("more fixed products than slots")
    best = None  # (total, combo)
    for size in range(0, min(free, len(pool)) + 1):
        for combo in itertools.combinations(pool, size):
            A = tuple(fixed) + combo
            u = units_fn(A)
            base = sum(fn(u[pid]) for pid, fn in fixed.items())
            vals = [tuple(x - filler for x in value_fn(pid, u[pid])) for pid in combo]
            total, _ = _allocate(vals, budget)
            if total == NEG:
                continue
            total += base
            if best is None or total > best[0] + 1e-9:
                best = (total, combo)
    total, combo = best
    A = tuple(fixed) + combo
    u = units_fn(A)
    vals = [tuple(x - filler for x in value_fn(pid, u[pid])) for pid in combo]
    _, alloc = _allocate(vals, budget, track=True)
    messages = {pid: 0 for pid in fixed}
    values = {pid: fn(u[pid]) for pid, fn in fixed.items()}
    for pid, n, v in zip(combo, alloc, vals):
        messages[pid] = n
        values[pid] = v[n - 1] + filler
    order = {pid: i for i, pid in enumerate(scn.product_ids)}
    listed = tuple(sorted(A, key=order.get))
    profit = sum(values.values()) + (slots - len(A)) * filler
    return Plan(profit=profit, assortment=listed, messages={p: messages[p] for p in listed},
                units={p: u[p] for p in listed}, values={p: values[p] for p in listed})


def solve(scn, budget: int = None) -> Plan:
    """The perfect-information optimum (budget defaults to the scenario's M)."""
    return optimise(scn, lambda pid, units: profile(scn, pid, units),
                    scn.budget if budget is None else budget, scn.slots, scn.filler_profit)


def brute_force(scn, budget: int = None) -> float:
    """Reference optimum by plain enumeration of every assortment and every message split
    (no pruning, no knapsack). Only for tiny instances (tests)."""
    M = scn.budget if budget is None else budget
    best = scn.slots * scn.filler_profit
    for size in range(1, scn.slots + 1):
        for A in itertools.combinations(scn.product_ids, size):
            u = scn.units(A)
            for ns in itertools.product(range(1, 7), repeat=size):
                if sum(ns) > M:
                    continue
                s = sum(best_terms_profit(scn, pid, n, u[pid]) for pid, n in zip(A, ns))
                best = max(best, s + (scn.slots - size) * scn.filler_profit)
    return best


def best_terms_profit(scn, pid: str, n: int, units: float) -> float:
    """Retailer profit of economics.best_terms at allowance(n), computed from scratch."""
    from ..economics import best_terms, retailer_profit
    s = scn.product(pid)
    t = best_terms(s.p, units, s.Q_B, s.w0, s.w_floor, s.r_cap, s.F_cap, s.allowance(n))
    return retailer_profit(t, s.p, units)
