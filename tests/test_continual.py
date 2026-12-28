"""Tests for the Continual Microworld Evaluation Harness."""

from one_deal.continual.harness import ContinualWorld, run_continual_benchmark


def test_continual_determinism():
    a = ContinualWorld("warehouse", world_seed=5, n_episodes=4, mode="drifting").run_agent("symbolic_world_model")
    b = ContinualWorld("warehouse", world_seed=5, n_episodes=4, mode="drifting").run_agent("symbolic_world_model")
    assert a == b


def test_continual_compression_and_adaptation_warehouse():
    res = run_continual_benchmark("warehouse", seeds=list(range(100, 108)), mode="drifting", n_episodes=5, workers=2)
    sym = res["agents"]["symbolic_world_model"]
    exp = res["agents"]["expansive_memory"]
    assert res["compression_ratio"] > 5.0, f"expected >5x compression, got {res['compression_ratio']}x"
    assert sym["final_bytes"] < exp["final_bytes"]


def test_continual_shadow_mode_runs():
    res = run_continual_benchmark("warehouse", seeds=[201, 202], mode="stationary", n_episodes=3, shadow_episodes=2, workers=2)
    assert len(res["agents"]["symbolic_world_model"]["ep_means"]) == 3


def test_continual_demand_and_season_smoke():
    rd = run_continual_benchmark("demand", seeds=[301, 302], mode="drifting", n_episodes=4, workers=2)
    assert rd["compression_ratio"] > 3.0
    rs = run_continual_benchmark("season", seeds=[401], mode="stationary", n_episodes=3, workers=1)
    assert len(rs["agents"]["symbolic_world_model"]["ep_means"]) == 3
