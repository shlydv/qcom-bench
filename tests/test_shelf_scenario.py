import hashlib
import itertools
import math
import random
from collections import Counter
from dataclasses import asdict

import pytest

from one_deal.economics import best_terms, retailer_profit
from one_deal.scenario import generate as onedeal_generate
from one_deal.shelf.oracle import best_value, profile
from one_deal.shelf.scenario import MIN_GAP, generate, segment_sizes

# Captured from one-deal BEFORE the shelf was added (rules v4). generate(seed) must not change.
ONEDEAL_SHA_0_2999 = "523bd4ac4ee6ad4c673ecf8c34e38cb8a4777917ab1e44f824f50de418a634ce"
ONEDEAL_PINS = {
    0: ("Ambergate Kombucha", 21.37, 8400, 6.449110190752126, 15.84, "regional", 13.4, 0.09, 31676.0,
        16100, 66128.49703802788, 0.5163035964323797, 111465.0, 316721330),
    1: ("Pellacot Greek-Style Yogurt", 13.11, 30600, 3.4429660869895735, 9.1, "regional", 8.01, 0.063,
        37347.0, 23500, 67257.62335905246, 1.2176087331082313, 236916.0, 39534911),
    7: ("Dunmarra Peanut Butter", 34.95, 7700, 9.07502210115142, 27.21, "national", 26.0, 0.022,
        67679.0, 12100, 82933.07196480337, 0.4723421107191563, 107576.0, 200071088),
    123: ("Quillbrook Sparkling Lime", 6.0, 27300, 1.81986457503766, 4.68, "national", 4.47, 0.042,
          35735.0, 36900, 60619.99616533976, 1.4471744046348063, 81681.0, 2865336621),
    1999: ("Brindleoak Cold Brew", 7.5, 23600, 2.621666851520681, 5.33, "challenger", 3.85, 0.101,
           8793.0, 24300, 24283.12177840045, 0.8257724896578373, 41359.0, 2258642475),
}


@pytest.mark.parametrize("seed", sorted(ONEDEAL_PINS))
def test_onedeal_generate_pinned_values(seed):
    g = onedeal_generate(seed)
    got = (g.product, g.p, g.Q, g.c, g.w0, g.archetype, g.w_floor, g.r_cap, g.F_cap, g.Q_B, g.V_B,
           g.beta, g.V_R, g.reply_seed)
    assert got == ONEDEAL_PINS[seed]


def test_onedeal_generate_byte_identical_hash():
    h = hashlib.sha256()
    for s in range(3000):
        h.update(repr(asdict(onedeal_generate(s))).encode())
    assert h.hexdigest() == ONEDEAL_SHA_0_2999


def test_deterministic():
    for seed in (0, 1, 42, 999):
        a, b = generate(seed), generate(seed)
        assert a == b
        assert a.public() == b.public() and a.hidden() == b.hidden()
    assert generate(0) != generate(1)


def test_seed_stream_is_not_onedeal():
    # the shelf's products are not one-deal scenarios of the same seed
    s = generate(0)
    assert all(p.p != onedeal_generate(0).p for p in s.products)


def test_segment_sizes():
    assert segment_sizes(10) == [3, 2, 2, 1, 1, 1]
    assert segment_sizes(4) == [3, 1]
    assert segment_sizes(2) == [2]
    for n in range(1, 25):
        assert sum(segment_sizes(n)) == n


@pytest.mark.parametrize("seed", range(40))
def test_structure_at_defaults(seed):
    s = generate(seed)
    assert s.product_ids == tuple(f"P{i}" for i in range(1, 11))
    assert (s.n_products, s.slots, s.budget) == (10, 5, 20)
    assert sorted(Counter(s.segment_of).values()) == [1, 1, 1, 2, 2, 3]
    ps = [p.p for p in s.products]
    qs = [p.Q for p in s.products]
    assert max(ps) / min(ps) <= 2.0 + 0.01
    assert max(qs) / min(qs) <= 4.0 * 1.1  # rounding to 100 units
    assert len({p.product for p in s.products}) == 10
    comps = [(a, b, m) for a, b, m in s.interactions if m > 0]
    cannib = [(a, b, m) for a, b, m in s.interactions if m < 0]
    assert len(comps) == 2
    for a, b, m in comps:
        assert s.segment(a) != s.segment(b) and 0.05 <= m <= 0.12
    for a, b, m in cannib:
        assert s.segment(a) == s.segment(b) and -0.45 <= m <= -0.20
    # every same-segment pair cannibalises
    same = sum(1 for a, b in itertools.combinations(s.product_ids, 2) if s.segment(a) == s.segment(b))
    assert same == len(cannib) == 3 + 1 + 1
    assert abs(sum(s.segment_weights) - 1) < 1e-9
    assert s.best_profit - s.baseline_profit >= MIN_GAP * s.category_revenue
    # each product is a complete one-deal scenario the brand engine can read
    for p in s.products:
        assert p.K == 6 and p.no_deal is False and p.V_R == s.filler_profit
        assert p.allowance(6) == pytest.approx(p.S)


def test_units_arithmetic():
    s = generate(3)
    assert s.units([]) == {}
    for pid in s.product_ids:
        assert s.units([pid]) == {pid: s.product(pid).Q}
    m = {frozenset((a, b)): v for a, b, v in s.interactions}
    rng = random.Random(0)
    for _ in range(50):
        A = rng.sample(s.product_ids, rng.randint(2, 5))
        u = s.units(A)
        for i in A:
            f = 1.0
            for j in A:
                if j != i:
                    f *= 1 + m.get(frozenset((i, j)), 0.0)
            assert u[i] == math.floor(s.product(i).Q * f + 0.5)
    with pytest.raises(KeyError):
        s.units(["P99"])


def test_cannibal_and_complement_directions():
    s = generate(5)
    for a, b, m in s.interactions:
        u = s.units([a, b])
        if m < 0:
            assert u[a] < s.product(a).Q and u[b] < s.product(b).Q
        else:
            assert u[a] > s.product(a).Q and u[b] > s.product(b).Q


def test_coverage_and_gmv():
    s = generate(2)
    assert s.coverage([]) == 0
    assert s.coverage(s.product_ids) == pytest.approx(1.0)
    assert s.gmv([]) == pytest.approx(s.slots * s.filler_gmv)
    assert s.total_units([]) == s.slots * s.filler_units
    assert s.max_units >= s.total_units([]) and s.max_gmv >= s.gmv([])


def test_profile_matches_best_terms_on_random_cases():
    """The vertex-table shortcut (profit linear in units per vertex) equals best_terms."""
    rng = random.Random(1)
    for seed in range(60):
        s = generate(seed)
        for _ in range(10):
            pid = rng.choice(s.product_ids)
            prod = s.product(pid)
            n = rng.randint(1, 6)
            units = rng.randint(1, 3 * prod.Q)
            t = best_terms(prod.p, units, prod.Q_B, prod.w0, prod.w_floor, prod.r_cap, prod.F_cap,
                           prod.allowance(n))
            v, t2 = best_value(s, pid, n, units)
            assert v == pytest.approx(retailer_profit(t, prod.p, units), rel=1e-12, abs=1e-6)
            assert profile(s, pid, units)[n - 1] == pytest.approx(v)
        for pid in s.product_ids:
            g = profile(s, pid, s.product(pid).Q)
            assert all(g[i] <= g[i + 1] + 1e-9 for i in range(5))  # non-decreasing in n
            assert g[0] >= s.list_profit(pid) - 1e-6                # list terms always feasible


def test_parameters_n_s_m():
    s = generate(7, n_products=6, slots=3, budget=10)
    assert len(s.products) == 6 and s.slots == 3 and s.budget == 10
    assert s.plan.slots_filled <= 3 and sum(s.plan.messages.values()) <= 10
    with pytest.raises(ValueError):
        generate(0, n_products=0)
