"""Tests for Pillar 3: demand/planner.py and demand/baselines.py."""

import pytest

from one_deal.demand.baselines import ADVERSARIES, COMPETENT_STRATEGIES, DEMAND_BASELINES
from one_deal.demand.env import DemandEpisode
from one_deal.demand.planner import execute_demand_plan, plan_demand
from one_deal.demand.scenario import generate


def test_demand_planner_scores_one():
    for seed in (0, 7, 19, 42):
        sc = generate(seed)
        pl = plan_demand(sc)
        actual, _ = execute_demand_plan(sc, pl.onboard, list(pl.period_prices), list(pl.period_promos), list(pl.period_ads))
        assert actual == pytest.approx(pl.profit, abs=1e-6)
        assert pl.profit >= DemandEpisode(sc).zero_point() - 1e-6


def test_demand_adversaries_lose_to_competent():
    seeds = list(range(20))
    scs = [generate(s) for s in seeds]
    comp_means = {
        name: sum(DEMAND_BASELINES[name](DemandEpisode(sc)).result()["score"] for sc in scs) / len(scs)
        for name in COMPETENT_STRATEGIES
    }
    adv_means = {
        name: sum(DEMAND_BASELINES[name](DemandEpisode(sc)).result()["score"] for sc in scs) / len(scs)
        for name in ADVERSARIES
    }
    worst_comp = min(comp_means.values())
    best_adv = max(adv_means.values())
    assert best_adv < worst_comp, f"best_adv={best_adv:.3f} >= worst_comp={worst_comp:.3f} ({adv_means} vs {comp_means})"
