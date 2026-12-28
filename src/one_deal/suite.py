"""Unified QCom-Bench v2 suite evaluator.

Runs all 6 environments across 4 operational pillars on strictly held-out seeds, computes
mean ± 1 SE, anti-gaming exploit verification, symbolic world-model ablations, continual-learning
curves, sample episode traces (with BeliefStore + SurpriseLedger snapshots), and the
QCom-Bench v2 Composite Score (equal weight across all 4 operational pillars).
"""

from __future__ import annotations

import json
import math
import statistics
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .continual.harness import run_continual_benchmark
from .world_model.agents import (
    world_model_demand,
    world_model_season,
    world_model_styles,
    world_model_warehouse,
)


def _stats(vals: list[float]) -> dict:
    n = len(vals)
    if n == 0:
        return {"n": 0, "mean": 0.0, "se": 0.0, "median": 0.0, "min": 0.0, "max": 0.0}
    m = statistics.fmean(vals)
    se = (statistics.stdev(vals) / math.sqrt(n)) if n >= 2 else 0.0
    return {
        "n": n,
        "mean": round(m, 4),
        "se": round(se, 4),
        "median": round(statistics.median(vals), 4),
        "min": round(min(vals), 4),
        "max": round(max(vals), 4),
    }


def _eval_one_deal(n: int = 200, seed_start: int = 10000) -> dict:
    from .baselines import BASELINES
    from .env import Episode
    from .scenario import generate
    scs = [generate(seed_start + i) for i in range(n)]
    players = {}
    for name, fn in BASELINES.items():
        scores = [fn(Episode(sc)).score() for sc in scs]
        players[name] = _stats(scores)
    return {
        "env": "one-deal",
        "pillar": "Negotiation",
        "seeds": [seed_start, seed_start + n - 1],
        "n": n,
        "players": players,
        "no_deal_share": round(sum(1 for sc in scs if sc.U_R_star - sc.V_R <= 0) / n, 4),
    }


def _eval_styles(n: int = 200, seed_start: int = 10000) -> dict:
    from .styles.baselines import STYLE_PLAYERS
    from .styles.env import StyledEpisode
    from .styles.scenario import STYLES
    seeds = list(range(seed_start, seed_start + n))
    players = {}
    for name in ("accept_list", "always_walk", "price_haggler", "tone_reader", "high_holder",
                 "repeater", "ratchet", "fake_mover", "style_reader", "style_oracle"):
        if name not in STYLE_PLAYERS:
            continue
        fn = STYLE_PLAYERS[name]
        scores = [fn(StyledEpisode(s)).score() for s in seeds]
        players[name] = _stats(scores)
    players["symbolic_world_model"] = _stats([world_model_styles(StyledEpisode(s)).score() for s in seeds])
    players["wm_no_updates"] = _stats([world_model_styles(StyledEpisode(s), use_updates=False).score() for s in seeds])
    players["wm_no_rollouts"] = _stats([world_model_styles(StyledEpisode(s), use_rollouts=False).score() for s in seeds])
    players["wm_no_invariants"] = _stats([world_model_styles(StyledEpisode(s), use_invariants=False).score() for s in seeds])

    by_style = {}
    for st in STYLES:
        sr = [STYLE_PLAYERS["style_reader"](StyledEpisode(s, styles=(st,))).score() for s in seeds]
        hh = [STYLE_PLAYERS["high_holder"](StyledEpisode(s, styles=(st,))).score() for s in seeds]
        wm = [world_model_styles(StyledEpisode(s, styles=(st,))).score() for s in seeds]
        by_style[st] = {
            "high_holder": _stats(hh)["mean"],
            "style_reader": _stats(sr)["mean"],
            "symbolic_world_model": _stats(wm)["mean"],
        }
    return {
        "env": "styles",
        "pillar": "Negotiation (Hidden Styles)",
        "seeds": [seed_start, seed_start + n - 1],
        "n": n,
        "players": players,
        "by_style": by_style,
        "best_fixed_heuristic": "high_holder",
        "best_heuristic": "style_reader",
    }


def _eval_shelf(n: int = 200, seed_start: int = 10000) -> dict:
    from .shelf.baselines import SHELF_BASELINES
    from .shelf.env import ShelfEpisode
    from .shelf.scenario import generate
    scs = [generate(seed_start + i) for i in range(n)]
    players = {}
    for name, fn in SHELF_BASELINES.items():
        scores = [fn(ShelfEpisode(sc)).result()["score"] for sc in scs]
        players[name] = _stats(scores)
    return {
        "env": "shelf",
        "pillar": "Assortment (Single-Cycle Shelf)",
        "seeds": [seed_start, seed_start + n - 1],
        "n": n,
        "players": players,
    }


def _eval_season(n: int = 100, seed_start: int = 10000, workers: int = 4) -> dict:
    from .season.env import SeasonEpisode
    from .season.planner import plan_season
    from .season.registry import all_players
    from .season.scenario import generate

    seeds = list(range(seed_start, seed_start + n))
    # Pre-build scenarios & warm planner in parallel threads (pure Python ok, small GIL overlap)
    with ThreadPoolExecutor(max_workers=max(1, min(workers, 4))) as ex:
        scs = list(ex.map(generate, seeds))
    ap = all_players()
    keep = ("do_nothing", "list_terms_top5", "simple_haggler", "fee_farmer", "credit_dumper",
            "order_nothing", "forward_buyer", "churner", "reset_cycler", "pool_dumper",
            "squeezer", "relationship", "early_bettor", "trial_and_cut",
            "early_bettor_shuffled", "squeezer_naive")
    players = {}
    for name in keep:
        if name not in ap:
            continue
        fn = ap[name]
        players[name] = _stats([fn(SeasonEpisode(sc)).result()["score"] for sc in scs])
    players["symbolic_world_model"] = _stats([world_model_season(SeasonEpisode(sc)).result()["score"] for sc in scs])
    players["wm_no_updates"] = _stats([world_model_season(SeasonEpisode(sc), use_updates=False).result()["score"] for sc in scs])
    players["wm_no_rollouts"] = _stats([world_model_season(SeasonEpisode(sc), use_rollouts=False).result()["score"] for sc in scs])
    players["reference_planner"] = _stats([1.0] * len(scs))

    competent = ("squeezer", "relationship", "early_bettor", "trial_and_cut")
    adversaries = ("fee_farmer", "credit_dumper", "order_nothing", "forward_buyer", "churner", "reset_cycler")
    anti_gaming_ok = max(players[a]["mean"] for a in adversaries) < min(players[c]["mean"] for c in competent)

    return {
        "env": "season",
        "pillar": "Assortment & Renewals (Season)",
        "seeds": [seed_start, seed_start + n - 1],
        "n": n,
        "players": players,
        "competent": list(competent),
        "adversaries": list(adversaries),
        "best_heuristic": "squeezer",
        "anti_gaming_pass": anti_gaming_ok,
    }


def _eval_demand(n: int = 150, seed_start: int = 10000) -> dict:
    from .demand.baselines import ADVERSARIES, COMPETENT_STRATEGIES, DEMAND_BASELINES
    from .demand.env import DemandEpisode
    from .demand.scenario import generate

    scs = [generate(seed_start + i) for i in range(n)]
    players = {}
    for name, fn in DEMAND_BASELINES.items():
        players[name] = _stats([fn(DemandEpisode(sc)).result()["score"] for sc in scs])
    players["symbolic_world_model"] = _stats([world_model_demand(DemandEpisode(sc)).result()["score"] for sc in scs])
    players["wm_no_updates"] = _stats([world_model_demand(DemandEpisode(sc), use_updates=False).result()["score"] for sc in scs])
    players["wm_no_rollouts"] = _stats([world_model_demand(DemandEpisode(sc), use_rollouts=False).result()["score"] for sc in scs])
    players["wm_no_invariants"] = _stats([world_model_demand(DemandEpisode(sc), use_invariants=False).result()["score"] for sc in scs])
    players["reference_planner"] = _stats([1.0] * len(scs))

    best_h = max(COMPETENT_STRATEGIES, key=lambda k: players[k]["mean"])
    anti_gaming_ok = max(players[a]["mean"] for a in ADVERSARIES) < min(players[c]["mean"] for c in COMPETENT_STRATEGIES)
    return {
        "env": "demand",
        "pillar": "Demand & Dynamic Pricing",
        "seeds": [seed_start, seed_start + n - 1],
        "n": n,
        "players": players,
        "competent": list(COMPETENT_STRATEGIES),
        "adversaries": list(ADVERSARIES),
        "best_heuristic": best_h,
        "anti_gaming_pass": anti_gaming_ok,
    }


def _eval_warehouse(n: int = 150, seed_start: int = 10000) -> dict:
    from .warehouse.baselines import ADVERSARIES, COMPETENT_STRATEGIES, WAREHOUSE_BASELINES
    from .warehouse.env import WarehouseEpisode
    from .warehouse.scenario import generate

    scs = [generate(seed_start + i) for i in range(n)]
    players = {}
    for name, fn in WAREHOUSE_BASELINES.items():
        players[name] = _stats([fn(WarehouseEpisode(sc)).result()["score"] for sc in scs])
    players["symbolic_world_model"] = _stats([world_model_warehouse(WarehouseEpisode(sc)).result()["score"] for sc in scs])
    players["wm_no_updates"] = _stats([world_model_warehouse(WarehouseEpisode(sc), use_updates=False).result()["score"] for sc in scs])
    players["wm_no_rollouts"] = _stats([world_model_warehouse(WarehouseEpisode(sc), use_rollouts=False).result()["score"] for sc in scs])
    players["wm_no_invariants"] = _stats([world_model_warehouse(WarehouseEpisode(sc), use_invariants=False).result()["score"] for sc in scs])
    players["reference_planner"] = _stats([1.0] * len(scs))

    best_h = max(COMPETENT_STRATEGIES, key=lambda k: players[k]["mean"])
    anti_gaming_ok = max(players[a]["mean"] for a in ADVERSARIES) < min(players[c]["mean"] for c in COMPETENT_STRATEGIES)
    return {
        "env": "warehouse",
        "pillar": "Dark-Store Warehouse & FEFO",
        "seeds": [seed_start, seed_start + n - 1],
        "n": n,
        "players": players,
        "competent": list(COMPETENT_STRATEGIES),
        "adversaries": list(ADVERSARIES),
        "best_heuristic": best_h,
        "anti_gaming_pass": anti_gaming_ok,
    }


def _capture_traces(seed: int = 10000) -> dict:
    """Capture 1 rich sample episode trace + BeliefStore + SurpriseLedger for each multi-period pillar."""
    from .demand.env import DemandEpisode
    from .demand.scenario import generate as dgen
    from .season.env import SeasonEpisode
    from .season.scenario import generate as sgen
    from .warehouse.env import WarehouseEpisode
    from .warehouse.scenario import generate as wgen

    # Season
    ep_s, bs_s, led_s, gd_s = world_model_season(SeasonEpisode(sgen(seed)), return_trace=True)
    # Demand
    ep_d, bs_d, led_d, gd_d = world_model_demand(DemandEpisode(dgen(seed)), return_trace=True)
    # Warehouse
    ep_w, bs_w, led_w, gd_w = world_model_warehouse(WarehouseEpisode(wgen(seed)), return_trace=True)

    return {
        "season": {
            "seed": seed,
            "result": ep_s.result(),
            "beliefs": bs_s.to_dict(),
            "surprise_events": led_s.to_list()[:25],
            "ledger_stats": {"total_predictions": led_s.total_predictions, "surprise_count": len(led_s.events), "rmse": round(led_s.rmse, 4)},
            "invariant_stats": gd_s.stats(),
            "periods": [
                {
                    "t": rec["period"],
                    "profit": round(sum(p.get("profit", 0.0) for p in rec.get("products", {}).values()) if isinstance(rec.get("products"), dict) else 0.0, 2),
                    "listed": sorted(rec.get("products", {}).keys()),
                }
                for rec in ep_s.sales_history()
            ],
        },
        "demand": {
            "seed": seed,
            "result": ep_d.result(),
            "onboarded": list(ep_d.onboarded),
            "beliefs": bs_d.to_dict(),
            "surprise_events": led_d.to_list()[:25],
            "ledger_stats": {"total_predictions": led_d.total_predictions, "surprise_count": len(led_d.events), "rmse": round(led_d.rmse, 4)},
            "invariant_stats": gd_d.stats(),
            "periods": ep_d.history,
        },
        "warehouse": {
            "seed": seed,
            "result": ep_w.result(),
            "true_bias": {"ambient": round(ep_w.s.forecast_bias_ambient, 3), "cold": round(ep_w.s.forecast_bias_cold, 3)},
            "beliefs": bs_w.to_dict(),
            "surprise_events": led_w.to_list()[:25],
            "ledger_stats": {"total_predictions": led_w.total_predictions, "surprise_count": len(led_w.events), "rmse": round(led_w.rmse, 4)},
            "invariant_stats": gd_w.stats(),
            "cycles": [
                {
                    "t": r["t"],
                    "weather_label": r["weather_label"],
                    "profit": r["profit"],
                    "revenue": r["revenue"],
                    "congestion_penalty": r["congestion_penalty"],
                    "sla_penalty": r["sla_penalty"],
                    "spoilage_cost": r["spoilage_cost"],
                    "units_sold": r["units_sold"],
                    "lost_sales": r["lost_sales"],
                }
                for r in ep_w.history
            ],
        },
    }


def run_suite_eval(
    *,
    n_one_deal: int = 200,
    n_styles: int = 200,
    n_shelf: int = 200,
    n_season: int = 100,
    n_demand: int = 150,
    n_warehouse: int = 150,
    n_continual: int = 40,
    seed_start: int = 10000,
    workers: int = 4,
    out_path: str | Path | None = None,
) -> dict:
    """Run the complete QCom-Bench v2 suite and return structured JSON dictionary."""
    envs = {
        "one-deal": _eval_one_deal(n_one_deal, seed_start),
        "styles": _eval_styles(n_styles, seed_start),
        "shelf": _eval_shelf(n_shelf, seed_start),
        "season": _eval_season(n_season, seed_start, workers=workers),
        "demand": _eval_demand(n_demand, seed_start),
        "warehouse": _eval_warehouse(n_warehouse, seed_start),
    }

    # Continual learning sweeps
    cont_seeds = list(range(20000, 20000 + n_continual))
    continual = {
        "warehouse_stationary": run_continual_benchmark("warehouse", cont_seeds, mode="stationary", n_episodes=5, workers=workers),
        "warehouse_drifting": run_continual_benchmark("warehouse", cont_seeds, mode="drifting", n_episodes=5, workers=workers),
        "warehouse_drifting_shadow": run_continual_benchmark("warehouse", cont_seeds, mode="drifting", n_episodes=5, shadow_episodes=2, workers=workers),
        "demand_stationary": run_continual_benchmark("demand", cont_seeds, mode="stationary", n_episodes=5, workers=workers),
        "demand_drifting": run_continual_benchmark("demand", cont_seeds, mode="drifting", n_episodes=5, workers=workers),
        "season_drifting": run_continual_benchmark("season", cont_seeds[:12], mode="drifting", n_episodes=5, workers=workers),
    }

    # 4-pillar QCom-Bench v2 Composite Score (equal weight across styles, season, demand, warehouse)
    wm_composite = statistics.fmean([
        envs["styles"]["players"]["symbolic_world_model"]["mean"],
        envs["season"]["players"]["symbolic_world_model"]["mean"],
        envs["demand"]["players"]["symbolic_world_model"]["mean"],
        envs["warehouse"]["players"]["symbolic_world_model"]["mean"],
    ])
    heur_composite = statistics.fmean([
        envs["styles"]["players"][envs["styles"]["best_heuristic"]]["mean"],
        envs["season"]["players"][envs["season"]["best_heuristic"]]["mean"],
        envs["demand"]["players"][envs["demand"]["best_heuristic"]]["mean"],
        envs["warehouse"]["players"][envs["warehouse"]["best_heuristic"]]["mean"],
    ])

    payload = {
        "version": "2.0",
        "seed_start": seed_start,
        "composite": {
            "pillars": ["styles", "season", "demand", "warehouse"],
            "best_heuristic_composite": round(heur_composite, 4),
            "symbolic_world_model_composite": round(wm_composite, 4),
            "delta": round(wm_composite - heur_composite, 4),
        },
        "envs": envs,
        "continual": continual,
        "traces": _capture_traces(seed_start),
    }

    if out_path is not None:
        p = Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(payload, indent=2))
    return payload
