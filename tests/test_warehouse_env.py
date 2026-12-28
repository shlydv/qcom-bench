"""Tests for Pillar 4: warehouse/scenario.py and warehouse/env.py."""

import pytest

from one_deal.warehouse.baselines import WAREHOUSE_BASELINES
from one_deal.warehouse.env import WarehouseEpisode, _consume_fefo
from one_deal.warehouse.scenario import CYCLES, generate


def test_warehouse_determinism():
    a = generate(17)
    b = generate(17)
    assert a.public() == b.public()
    assert a.hidden() == b.hidden()


def test_warehouse_public_hidden_separation():
    sc = generate(5)
    pub_keys = set(sc.public().keys())
    hid_keys = set(sc.hidden().keys())
    assert pub_keys.isdisjoint(hid_keys)
    for forbidden in ("base_demand", "weather_true_mult", "forecast_bias_ambient", "forecast_bias_cold"):
        assert forbidden not in pub_keys


def test_fefo_consumes_oldest_first():
    lots = [[10, 0], [5, 2], [7, 1]]
    sold, taken = _consume_fefo(lots, 8)
    assert sold == 8
    assert taken == [[5, 2], [3, 1]]
    assert lots == [[4, 1], [10, 0]]


def test_warehouse_invalid_actions_inert():
    ep = WarehouseEpisode(2)
    assert "error" in ep.transfer_stock("DS1", "DS1", ep.s.sku_ids[0], 5)
    assert "error" in ep.transfer_stock("DS1", "DS2", ep.s.sku_ids[0], 999999)
    assert "error" in ep.markdown_batch("DS1", ep.s.sku_ids[0], 0.9)
    sk = ep.s.skus[0]
    bad_qty = sk.case_pack + 1
    assert "error" in ep.submit_orders({"DS1": {sk.sku_id: bad_qty}})
    assert ep.t == 1 and ep.errors == 4


def test_warehouse_static_par_scores_zero():
    for seed in range(5):
        ep = WAREHOUSE_BASELINES["static_par"](WarehouseEpisode(seed))
        res = ep.result()
        assert res["score"] == pytest.approx(0.0, abs=1e-4)
        assert ep.done and len(ep.history) == CYCLES
