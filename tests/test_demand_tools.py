"""Tests for Pillar 3: demand/tools.py parity, validation, and zero hidden leaks."""

import json

import pytest

from one_deal.demand.baselines import DEMAND_BASELINES
from one_deal.demand.env import DemandEpisode
from one_deal.demand.scenario import PERIODS
from one_deal.demand.tools import DemandToolEpisode, call_tool, complete_abandoned


def test_demand_tools_no_hidden_leaks():
    ep = DemandToolEpisode(12)
    blob = json.dumps([
        call_tool(ep, "get_market", {}),
        call_tool(ep, "get_status", {}),
        call_tool(ep, "get_search_telemetry", {}),
        call_tool(ep, "get_sales_history", {}),
    ])
    for secret in ("gap_type", "price_elasticity", "fatigue_sens", "base_appeal", "blip_period", "festival_uplift_true", "seg_elast"):
        assert secret not in blob


def test_demand_tools_validation_errors():
    ep = DemandToolEpisode(3)
    assert "error" in call_tool(ep, "unknown_tool", {})
    assert "error" in call_tool(ep, "get_market", {"bogus": 1})
    assert "error" in call_tool(ep, "margin_calculator", {"sku": "BAD", "price": 5.0})
    assert "error" in call_tool(ep, "get_result", {})
    assert ep.tool_errors == 4
    assert ep.t == 1


def test_demand_tools_parity_with_engine():
    for seed in range(10):
        # Engine direct
        ep_eng = DEMAND_BASELINES["elasticity_prober"](DemandEpisode(seed))
        # Through tool layer
        ep_tool = DemandToolEpisode(seed)
        pub = call_tool(ep_tool, "get_market", {})
        budget = pub["ad_budget_per_period"]
        skus = {r["id"]: r for r in pub["skus"]}
        for _ in range(PERIODS):
            prices = {pid: skus[pid]["base_price"] for pid in ep_tool.active_ids}
            orders = {pid: skus[pid]["house_forecast"] for pid in ep_tool.active_ids}
            ads = {ep_tool.active_ids[0]: round(budget * 0.5, 2)}
            res = call_tool(ep_tool, "submit_period", {"prices": prices, "orders": orders, "ad_spends": ads})
            assert "error" not in res
        # Direct mirror
        ep_dir = DemandEpisode(seed)
        for _ in range(PERIODS):
            prices = {pid: skus[pid]["base_price"] for pid in ep_dir.active_ids}
            orders = {pid: skus[pid]["house_forecast"] for pid in ep_dir.active_ids}
            ads = {ep_dir.active_ids[0]: round(budget * 0.5, 2)}
            ep_dir.submit_period(prices=prices, orders=orders, ad_spends=ads)
        assert ep_tool.profit == pytest.approx(ep_dir.profit, abs=1e-6)
        assert ep_eng.done and ep_tool.done


def test_demand_complete_abandoned():
    ep = DemandToolEpisode(9)
    call_tool(ep, "submit_period", {"prices": {}, "orders": {}})
    assert not ep.done
    complete_abandoned(ep)
    assert ep.done
    res = call_tool(ep, "get_result", {})
    assert "score" in res
