import itertools
import random

import pytest

from one_deal.shelf.baselines import oracle
from one_deal.shelf.env import ShelfEpisode
from one_deal.shelf.oracle import NEG, _allocate, brute_force, solve
from one_deal.shelf.scenario import generate


def test_oracle_replay_through_engine():
    """The oracle plan, played on grid terms through the real brand engine, scores >= 0.995;
    every listed brand closes on or before its planned message count."""
    worst = 1.0
    for seed in range(300):
        s = generate(seed)
        ep = oracle(ShelfEpisode(s))
        r = ep.result()
        worst = min(worst, r["score"])
        assert set(ep.deals) == set(s.plan.assortment)
        for pid in s.plan.assortment:
            assert ep.talks[pid].k <= s.plan.messages[pid]
        assert r["profit"] <= s.best_profit + 1e-6
    assert worst >= 0.995


@pytest.mark.parametrize("seed", range(12))
def test_oracle_matches_brute_force_on_tiny_instances(seed):
    rng = random.Random(seed)
    n, S, M = rng.choice([(3, 2, 4), (4, 2, 5), (4, 3, 7), (5, 2, 8), (5, 3, 9), (4, 3, 14)])
    s = generate(seed, n_products=n, slots=S, budget=M)
    assert solve(s).profit == pytest.approx(brute_force(s), rel=1e-12, abs=1e-6)


def test_brute_force_agrees_at_other_budgets():
    s = generate(3, n_products=5, slots=3, budget=8)
    for M in (3, 5, 8, 12, 18):
        assert solve(s, M).profit == pytest.approx(brute_force(s, M), rel=1e-12, abs=1e-6)


def test_allocate_against_enumeration():
    rng = random.Random(0)
    for _ in range(200):
        k = rng.randint(1, 5)
        vals = [tuple(sorted(rng.uniform(-5, 10) for _ in range(6))) for _ in range(k)]
        M = rng.randint(1, 30)
        best = NEG
        for ns in itertools.product(range(1, 7), repeat=k):
            if sum(ns) <= M:
                best = max(best, sum(v[n - 1] for v, n in zip(vals, ns)))
        tot, alloc = _allocate(vals, M, track=True)
        if best == NEG:
            assert tot == NEG
            continue
        assert tot == pytest.approx(best)
        assert sum(alloc) <= M and sum(v[n - 1] for v, n in zip(vals, alloc)) == pytest.approx(best)


def test_plan_respects_limits():
    for seed in range(50):
        s = generate(seed)
        pl = s.plan
        assert pl.slots_filled <= s.slots
        assert sum(pl.messages.values()) <= s.budget
        assert all(1 <= n <= 6 for n in pl.messages.values())
        assert pl.units == s.units(pl.assortment)
        assert pl.profit >= s.baseline_profit


def test_more_messages_never_hurt():
    for seed in range(20):
        s = generate(seed)
        vals = [solve(s, M).profit for M in (5, 10, 20, 30)]
        assert vals == sorted(vals)
