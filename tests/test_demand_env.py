"""Tests for Pillar 3: demand/scenario.py and demand/env.py."""

import pytest

from one_deal.demand.baselines import DEMAND_BASELINES
from one_deal.demand.env import DemandEpisode
from one_deal.demand.scenario import MAX_ONBOARD, PERIODS, generate


def test_demand_determinism():
    a = generate(42)
    b = generate(42)
    assert a.public() == b.public()
    assert a.hidden() == b.hidden()
    assert a.demand_noise == b.demand_noise


def test_demand_public_hidden_separation():
    sc = generate(7)
    pub_keys = set(sc.public().keys()) - {"skus"}
    hid_keys = set(sc.hidden().keys()) - {"skus"}
    assert pub_keys.isdisjoint(hid_keys)
    sku_pub = set(sc.public()["skus"][0].keys())
    sku_hid = set(sc.hidden()["skus"][sc.sku_ids[0]].keys())
    assert sku_pub.isdisjoint(sku_hid)
    for forbidden in ("gap_type", "price_elasticity", "promo_lift", "fatigue_sens", "base_appeal"):
        assert forbidden not in sku_pub


def test_demand_has_rising_hit_and_blip():
    for seed in range(25):
        sc = generate(seed)
        gtypes = [sc.sku(pid).gap_type for pid in sc.gap_ids]
        assert "rising_hit" in gtypes
        assert "blip" in gtypes


def test_demand_invalid_actions_inert():
    ep = DemandEpisode(3)
    res = ep.onboard_sku("NONEXISTENT")
    assert "error" in res and ep.errors == 1
    assert ep.onboarded == []

    # Invalid price out of bounds
    bad_p = {ep.active_ids[0]: 99999.0}
    res = ep.submit_period(prices=bad_p, orders={})
    assert "error" in res and ep.t == 1 and ep.errors == 2

    # Excess ad budget
    res = ep.submit_period(prices={}, ad_spends={ep.active_ids[0]: ep.s.ad_budget + 10.0}, orders={})
    assert "error" in res and ep.t == 1 and ep.errors == 3

    # Fractional order rejected
    res = ep.submit_period(prices={}, orders={ep.active_ids[0]: 1.5})
    assert "error" in res and ep.t == 1 and ep.errors == 4


def test_demand_onboard_slot_cap():
    ep = DemandEpisode(11)
    gaps = list(ep.s.gap_ids)
    for g in gaps[:MAX_ONBOARD]:
        assert ep.onboard_sku(g)["ok"] is True
    assert "error" in ep.onboard_sku(gaps[MAX_ONBOARD])
    assert len(ep.onboarded) == MAX_ONBOARD


def test_demand_promo_fatigue_lowers_ref_price():
    ep = DemandEpisode(5)
    pid = ep.active_ids[0]
    base_p = ep.s.sku(pid).base_price
    ep.submit_period(prices={pid: base_p}, promos={pid: 0.35}, orders={pid: 100})
    assert ep.ref_price[pid] < base_p * 0.90
    low_rp = ep.ref_price[pid]
    ep.submit_period(prices={pid: base_p}, promos={pid: 0.0}, orders={pid: 100})
    # Recovery is strictly slower than drop
    drop = base_p - low_rp
    recovery = ep.ref_price[pid] - low_rp
    assert 0 < recovery < drop


def test_demand_do_nothing_scores_zero():
    for seed in range(5):
        ep = DEMAND_BASELINES["do_nothing"](DemandEpisode(seed))
        res = ep.result()
        assert res["score"] == pytest.approx(0.0, abs=1e-4)
        assert ep.done and len(ep.history) == PERIODS
