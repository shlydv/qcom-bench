"""Tests for Pillar 4: warehouse/tools.py parity, validation, and zero hidden leaks."""

import json

import pytest

from one_deal.warehouse.env import WarehouseEpisode
from one_deal.warehouse.scenario import CYCLES
from one_deal.warehouse.tools import WarehouseToolEpisode, call_tool, complete_abandoned


def test_warehouse_tools_no_hidden_leaks():
    ep = WarehouseToolEpisode(8)
    blob = json.dumps([
        call_tool(ep, "get_network", {}),
        call_tool(ep, "get_status", {}),
        call_tool(ep, "get_inventory_ages", {}),
        call_tool(ep, "get_forecasts", {}),
        call_tool(ep, "get_records", {}),
    ])
    for secret in ("base_demand", "demand_trend", "weather_true_mult", "forecast_bias_ambient", "forecast_bias_cold"):
        assert secret not in blob


def test_warehouse_tools_validation_and_parity():
    ep_t = WarehouseToolEpisode(4)
    assert "error" in call_tool(ep_t, "bogus", {})
    assert "error" in call_tool(ep_t, "get_result", {})
    assert ep_t.tool_errors == 2

    ep_d = WarehouseEpisode(4)
    sk = ep_d.s.skus[0]
    for _ in range(CYCLES):
        mw = {"DS1": {sk.sku_id: sk.case_pack * 2}}
        res = call_tool(ep_t, "submit_orders", {"mw_orders": mw})
        assert "error" not in res
        ep_d.submit_orders(mw)
    assert ep_t.profit == pytest.approx(ep_d.profit, abs=1e-6)
    assert "score" in call_tool(ep_t, "get_result", {})


def test_warehouse_complete_abandoned():
    ep = WarehouseToolEpisode(6)
    call_tool(ep, "submit_orders", {"mw_orders": {}})
    complete_abandoned(ep)
    assert ep.done
