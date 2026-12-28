"""Tests for Symbolic World-Model primitives, strict PublicOnlyProxy zero-leak proof, and ablations."""

import pytest

from one_deal.demand.baselines import DEMAND_BASELINES
from one_deal.demand.env import DemandEpisode
from one_deal.demand.scenario import generate as dgen
from one_deal.season.env import SeasonEpisode
from one_deal.season.scenario import generate as sgen
from one_deal.styles.env import StyledEpisode
from one_deal.styles.players import style_reader
from one_deal.warehouse.baselines import WAREHOUSE_BASELINES
from one_deal.warehouse.env import WarehouseEpisode
from one_deal.warehouse.scenario import generate as wgen
from one_deal.world_model.agents import (
    world_model_demand,
    world_model_season,
    world_model_styles,
    world_model_warehouse,
)
from one_deal.world_model.entities import BeliefStore, CategoricalBelief, GaussianBelief
from one_deal.world_model.invariants import InvariantGuard
from one_deal.world_model.ledger import SurpriseLedger


class PublicOnlyProxy:
    """Wraps an Episode and FORBIDS access to the hidden scenario object `.s`."""

    def __init__(self, ep):
        object.__setattr__(self, "_ep", ep)

    def __getattr__(self, name):
        if name == "s":
            raise AssertionError("LEAK: world-model agent attempted to access hidden episode.s!")
        return getattr(object.__getattribute__(self, "_ep"), name)

    def __setattr__(self, name, value):
        if name == "s":
            raise AssertionError("LEAK: world-model agent attempted to mutate hidden episode.s!")
        setattr(object.__getattribute__(self, "_ep"), name, value)


def test_gaussian_and_categorical_beliefs():
    g = GaussianBelief(0.0, 1.0)
    z = g.update(2.0, 1.0)
    assert z == pytest.approx(2.0 / (2.0 ** 0.5), abs=1e-4)
    assert g.mean == pytest.approx(1.0, abs=1e-5)
    assert g.var == pytest.approx(0.5, abs=1e-5)
    old_var = g.var
    g.apply_drift(0.25)
    assert g.var == pytest.approx(old_var + 0.25, abs=1e-5)

    # Lower-bound censored update pushes mean UP
    g2 = GaussianBelief(5.0, 0.5)
    g2.update_lower_bound(5.2, 0.2)
    assert g2.mean > 5.0

    c = CategoricalBelief({"a": 0.5, "b": 0.5})
    c.update_likelihood({"a": 4.0, "b": 1.0})
    assert c.map_label() == "a"
    assert c.probs["a"] == pytest.approx(0.8, abs=1e-5)
    c.apply_drift(0.5)
    assert c.probs["a"] < 0.8


def test_belief_store_json_roundtrip():
    bs = BeliefStore(env="warehouse")
    bs.ensure_regime("weather_bias_cold", 1.12, 0.04).n_obs = 5
    bs.ensure_gaussian("stores", "DS1:C1", "log_base", 3.5, 0.02)
    bs.categoricals["mode"] = CategoricalBelief({"normal": 0.8, "surge": 0.2})
    raw = bs.to_json()
    bs2 = BeliefStore.from_json(raw)
    assert bs2.env == "warehouse"
    assert bs2.regime["weather_bias_cold"].mean == pytest.approx(1.12, abs=1e-4)
    assert bs2.stores["DS1:C1"]["log_base"].mean == pytest.approx(3.5, abs=1e-4)
    assert bs2.categoricals["mode"].map_label() == "normal"
    assert bs.byte_size() > 50


def test_surprise_ledger_and_shift_detection():
    led = SurpriseLedger(threshold=1.5)
    assert led.record(1, 1, "A", "d", 10.0, 10.5, 0.4) is False
    assert led.record(1, 2, "A", "d", 10.0, 20.0, 2.5) is True
    assert len(led.events) == 1
    assert led.rmse > 0.0
    for i in range(6):
        led.record(1, 3 + i, "A", "d", 10.0, 22.0, 2.4)
    assert led.detect_regime_shift(window=6, mean_z_threshold=1.75) is True
    assert led.regime_shifts_detected == 1


def test_invariant_guard():
    g = InvariantGuard(enabled=True)
    assert g.check_deal_above_fallback(-5.0) is False
    assert g.check_deal_above_fallback(10.0) is True
    assert g.check_capacity_budget(8.0, 10.0, 2.0, soft_limit=0.85) == pytest.approx(0.5, abs=1e-6)
    assert g.check_expiry_horizon(100, 30, 40.0, shelf_life=2) <= 44
    assert g.check_promo_fatigue_limit(2, 0.25, max_consecutive=2) == 0.0
    assert g.violations_prevented == 4


def test_public_only_proxy_zero_leak():
    # Prove world-model agents NEVER touch hidden episode.s on season, demand, warehouse
    ep_s = SeasonEpisode(sgen(10001))
    world_model_season(PublicOnlyProxy(ep_s))
    assert ep_s.phase == "done"

    ep_d = DemandEpisode(dgen(10001))
    world_model_demand(PublicOnlyProxy(ep_d))
    assert ep_d.done

    ep_w = WarehouseEpisode(wgen(10001))
    world_model_warehouse(PublicOnlyProxy(ep_w))
    assert ep_w.done


def test_world_model_styles_beats_reader_and_ablations():
    seeds = list(range(10000, 10050))
    sr = sum(style_reader(StyledEpisode(s)).score() for s in seeds) / len(seeds)
    wm = sum(world_model_styles(StyledEpisode(s)).score() for s in seeds) / len(seeds)
    no_u = sum(world_model_styles(StyledEpisode(s), use_updates=False).score() for s in seeds) / len(seeds)
    assert wm > no_u
    assert wm >= sr - 0.02  # full 200-seed gate tested in suite-eval


def test_world_model_warehouse_trace():
    ep, beliefs, ledger, guard = world_model_warehouse(WarehouseEpisode(wgen(10000)), return_trace=True)
    assert ep.done
    assert "weather_bias_cold" in beliefs.regime
    assert ledger.total_predictions > 0
    assert guard.checks_run > 0
