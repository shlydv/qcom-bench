import itertools
import random

import pytest

from one_deal.economics import (EPS, Terms, best_grid_terms, best_terms, concession, in_box,
                                retailer_profit, round_for_brand)
from one_deal.scenario import generate


def _args(s, budget):
    return (s.p, s.Q, s.Q_B, s.w0, s.w_floor, s.r_cap, s.F_cap, budget)


def _budgets(s, rng):
    cmax = concession(Terms(s.w_floor, s.F_cap, s.r_cap), s.p, s.Q_B, s.w0)
    return [0.0, s.A - s.V_B, rng.uniform(0, cmax), cmax * 1.2, rng.uniform(0, 0.2 * cmax)]


def test_best_terms_vs_brute_force_grid():
    rng = random.Random(123)
    n = 0
    for seed in range(200):
        s = generate(seed)
        budget = rng.choice(_budgets(s, rng))
        x = best_terms(*_args(s, budget))
        assert x is not None
        assert in_box(x, s.w_floor, s.p, s.F_cap, s.r_cap, tol=1e-7)
        assert concession(x, s.p, s.Q_B, s.w0) <= budget + 1e-6 * max(1, budget)
        best = retailer_profit(x, s.p, s.Q)
        G = 13
        ws = [s.w_floor + (s.p - s.w_floor) * i / (G - 1) for i in range(G)]
        Fs = [s.F_cap * i / (G - 1) for i in range(G)]
        rs = [s.r_cap * i / (G - 1) for i in range(G)]
        for w, F, r in itertools.product(ws, Fs, rs):
            t = Terms(w, F, r)
            if concession(t, s.p, s.Q_B, s.w0) <= budget:
                assert retailer_profit(t, s.p, s.Q) <= best + 1e-6 * max(1.0, best)
                n += 1
    assert n > 1000


def test_best_terms_infeasible_returns_none():
    s = generate(1)
    # minimum C over the box is at w=p, F=0, r=0
    cmin = concession(Terms(s.p, 0, 0), s.p, s.Q_B, s.w0)
    assert best_terms(*_args(s, cmin - 10)) is None
    assert best_terms(*_args(s, cmin + 1)) is not None


def test_best_grid_terms_feasible_on_grid_and_near_lp():
    rng = random.Random(5)
    for seed in range(200):
        s = generate(seed)
        for budget in _budgets(s, rng):
            g = best_grid_terms(*_args(s, budget))
            x = best_terms(*_args(s, budget))
            assert g is not None
            assert in_box(g, s.w_floor, s.p, s.F_cap, s.r_cap)
            assert concession(g, s.p, s.Q_B, s.w0) <= budget + EPS
            assert round(g.w * 100) == pytest.approx(g.w * 100, abs=1e-6)
            assert g.F == int(g.F)
            assert round(g.r * 1000) == pytest.approx(g.r * 1000, abs=1e-6)
            assert retailer_profit(g, s.p, s.Q) <= retailer_profit(x, s.p, s.Q) + 1e-6
            # grid loss is a few dollars plus at most one cent / one mill of slack
            assert retailer_profit(x, s.p, s.Q) - retailer_profit(g, s.p, s.Q) <= 0.01 * s.Q + 5


def test_best_grid_terms_vs_exhaustive_small_grid():
    """On small scenarios, compare with exhaustive enumeration over the w/r grid."""
    rng = random.Random(9)
    checked = 0
    for seed in range(4000):
        s = generate(seed)
        nw = round((s.p - s.w_floor) * 100) + 1
        nr = round(s.r_cap * 1000) + 1
        if nw * nr > 4000:
            continue
        budget = rng.choice(_budgets(s, rng))
        g = best_grid_terms(*_args(s, budget))
        best = -1e18
        for wi in range(round(s.w_floor * 100), round(s.p * 100) + 1):
            for ri in range(nr):
                w, r = wi / 100, ri / 1000
                slack = budget - concession(Terms(w, 0, r), s.p, s.Q_B, s.w0)
                F = min(s.F_cap, float(int(slack // 1)))
                if F < 0:
                    continue
                best = max(best, retailer_profit(Terms(w, F, r), s.p, s.Q))
        assert retailer_profit(g, s.p, s.Q) >= best - 3.0
        checked += 1
        if checked >= 25:
            break
    assert checked >= 10


def test_round_for_brand_moves_right_way():
    x = Terms(4.101, 1234.9, 0.0459)
    y = round_for_brand(x)
    assert y == Terms(4.11, 1234.0, 0.045)
    assert round_for_brand(Terms(4.10, 1234.0, 0.045)) == Terms(4.10, 1234.0, 0.045)
