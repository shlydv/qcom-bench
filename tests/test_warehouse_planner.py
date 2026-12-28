"""Tests for Pillar 4: warehouse/planner.py and warehouse/baselines.py."""

import pytest

from one_deal.warehouse.baselines import ADVERSARIES, COMPETENT_STRATEGIES, WAREHOUSE_BASELINES
from one_deal.warehouse.env import WarehouseEpisode
from one_deal.warehouse.planner import plan_warehouse
from one_deal.warehouse.scenario import generate


def test_warehouse_planner_beats_static_par():
    for seed in (0, 7, 19, 42):
        sc = generate(seed)
        pl = plan_warehouse(sc)
        zp = WarehouseEpisode(sc).zero_point()
        assert pl.profit > zp


def test_warehouse_adversaries_lose_to_competent():
    seeds = list(range(20))
    scs = [generate(s) for s in seeds]
    comp_means = {
        name: sum(WAREHOUSE_BASELINES[name](WarehouseEpisode(sc)).result()["score"] for sc in scs) / len(scs)
        for name in COMPETENT_STRATEGIES
    }
    adv_means = {
        name: sum(WAREHOUSE_BASELINES[name](WarehouseEpisode(sc)).result()["score"] for sc in scs) / len(scs)
        for name in ADVERSARIES
    }
    assert max(adv_means.values()) < min(comp_means.values()), f"{adv_means} vs {comp_means}"
