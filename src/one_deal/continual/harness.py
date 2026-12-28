"""Continual Microworld Evaluation Harness.

Compares three persistent agent architectures across K sequential episodes in the same microworld:
  1. stateless:            fresh BeliefStore every episode (no transfer, no staleness).
  2. expansive_memory:     appends full raw JSON episode logs; naive unweighted historical average
                           (bytes grow linearly, lags badly after Episode 3 regime shock).
  3. symbolic_world_model: persists compact typed BeliefStore + SurpriseLedger; detects regime shifts
                           via surprise z-scores and triggers adaptive forgetting; supports optional
                           offline shadow-mode pre-calibration before Episode 1.

Supports `"warehouse"`, `"demand"`, and `"season"` in `"stationary"` and `"drifting"` modes.
"""

from __future__ import annotations

import json
import math
import random
import statistics
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from ..world_model.agents import world_model_demand, world_model_season, world_model_warehouse
from ..world_model.entities import BeliefStore
from ..world_model.ledger import SurpriseLedger


def _se(vals: list[float]) -> float:
    if len(vals) < 2:
        return 0.0
    return statistics.stdev(vals) / math.sqrt(len(vals))


class ContinualWorld:
    """Generates sequential episodes sharing persistent latent physics (with optional Ep 3 shock)."""

    def __init__(self, env_name: str, world_seed: int, n_episodes: int = 5,
                 mode: str = "stationary", shadow_episodes: int = 0):
        if env_name not in ("warehouse", "demand", "season"):
            raise ValueError(f"unsupported continual env {env_name!r}")
        if mode not in ("stationary", "drifting"):
            raise ValueError(f"mode must be 'stationary' or 'drifting', got {mode!r}")
        self.env_name = env_name
        self.world_seed = int(world_seed)
        self.n_episodes = int(n_episodes)
        self.mode = mode
        self.shadow_episodes = int(shadow_episodes)
        self.rng = random.Random(f"continual:{env_name}:{world_seed}")
        self.shock_at = 3  # 1-indexed episode where drifting regime shifts
        self._sc_cache: dict[tuple[int, bool], object] = {}

        # Draw persistent latent physics for Phase A (before shock) and Phase B (after shock)
        if env_name == "warehouse":
            sign = 1.0 if self.rng.random() < 0.5 else -1.0
            self.bias_a = (1.30 if sign > 0 else 0.74, 1.32 if sign > 0 else 0.72)
            self.bias_b = (0.72 if sign > 0 else 1.34, 0.74 if sign > 0 else 1.32)
        elif env_name == "demand":
            sign = 1.0 if self.rng.random() < 0.5 else -1.0
            self.elast_mult_a = 1.35 if sign > 0 else 0.68
            self.elast_mult_b = 0.65 if sign > 0 else 1.40
        else:  # season
            sign = 1.0 if self.rng.random() < 0.5 else -1.0
            self.mem_a = 1.75 if sign > 0 else 0.20
            self.mem_b = 0.20 if sign > 0 else 1.75
            self.sig_a = 0.14 if sign > 0 else 0.52
            self.sig_b = 0.52 if sign > 0 else 0.14

    def _build_scenario(self, ep_idx: int, is_shadow: bool = False):
        """ep_idx is 1-indexed for live episodes; negative for shadow episodes."""
        key = (ep_idx, is_shadow)
        if key in self._sc_cache:
            return self._sc_cache[key]
        seed = self.world_seed * 100 + (50 + abs(ep_idx) if is_shadow else ep_idx)
        shocked = (self.mode == "drifting") and (not is_shadow) and (ep_idx >= self.shock_at)

        if self.env_name == "warehouse":
            from ..warehouse.scenario import generate as wgen
            sc = wgen(seed)
            ba, bc = self.bias_b if shocked else self.bias_a
            # Apply persistent systematic weather forecast bias cleanly
            new_fc = {}
            for t, tm in sc.weather_true_mult.items():
                lbl = sc.weather_forecast[t]["label"]
                noise_a = sc.weather_forecast[t]["ambient_mult"] / max(0.3, tm["ambient_mult"] * sc.forecast_bias_ambient)
                noise_c = sc.weather_forecast[t]["cold_mult"] / max(0.3, tm["cold_mult"] * sc.forecast_bias_cold)
                new_fc[t] = {
                    "label": lbl,
                    "ambient_mult": round(max(0.65, tm["ambient_mult"] * ba * noise_a), 3),
                    "cold_mult": round(max(0.65, tm["cold_mult"] * bc * noise_c), 3),
                }
            res = replace(sc, weather_forecast=new_fc, forecast_bias_ambient=ba, forecast_bias_cold=bc)
        elif self.env_name == "demand":
            from ..demand.scenario import generate as dgen
            sc = dgen(seed)
            em = self.elast_mult_b if shocked else self.elast_mult_a
            new_elast = tuple(max(0.5, min(6.0, e * em)) for e in sc.seg_elast)
            res = replace(sc, seg_elast=new_elast)
        else:
            from ..season.scenario import generate as sgen
            sc = sgen(seed)
            mem = self.mem_b if shocked else self.mem_a
            sig = self.sig_b if shocked else self.sig_a
            res = replace(sc, memory_strength=mem, signal_sigma=sig)
        self._sc_cache[key] = res
        return res

    def _make_episode(self, sc):
        if self.env_name == "warehouse":
            from ..warehouse.env import WarehouseEpisode
            return WarehouseEpisode(sc)
        if self.env_name == "demand":
            from ..demand.env import DemandEpisode
            return DemandEpisode(sc)
        from ..season.env import SeasonEpisode
        return SeasonEpisode(sc)

    def _run_shadow_replay(self, beliefs: BeliefStore, ledger: SurpriseLedger) -> None:
        """Digest offline historical shadow episodes into BeliefStore without incurring live risk."""
        for k in range(1, self.shadow_episodes + 1):
            sc = self._build_scenario(k, is_shadow=True)
            ep = self._make_episode(sc)
            if self.env_name == "warehouse":
                world_model_warehouse(ep, beliefs=beliefs, ledger=ledger, episode_idx=0)
            elif self.env_name == "demand":
                world_model_demand(ep, beliefs=beliefs, ledger=ledger, episode_idx=0)
            else:
                world_model_season(ep, beliefs=beliefs, ledger=ledger, episode_idx=0)

    def run_agent(self, agent_kind: str) -> dict:
        """Run one agent ('stateless' | 'expansive_memory' | 'symbolic_world_model') over Ep 1..N."""
        if agent_kind not in ("stateless", "expansive_memory", "symbolic_world_model"):
            raise ValueError(f"unknown agent_kind {agent_kind!r}")

        scores: list[float] = []
        rmses: list[float] = []
        bytes_curve: list[int] = []
        raw_log: list[dict] = []
        shifts_detected = 0

        beliefs = BeliefStore(env=self.env_name)
        ledger = SurpriseLedger(threshold=1.5)

        if agent_kind == "symbolic_world_model" and self.shadow_episodes > 0:
            self._run_shadow_replay(beliefs, ledger)

        # Expansive memory uses an unweighted cumulative average across ALL raw logged episodes
        exp_bias_amb_hist: list[float] = []
        exp_bias_cold_hist: list[float] = []
        exp_elast_hist: list[float] = []
        exp_mem_hist: list[float] = []

        for ep_idx in range(1, self.n_episodes + 1):
            sc = self._build_scenario(ep_idx, is_shadow=False)
            ep = self._make_episode(sc)

            if agent_kind == "stateless":
                b_use = BeliefStore(env=self.env_name)
                l_use = SurpriseLedger(threshold=1.5)
                if self.env_name == "warehouse":
                    ep, b_use, l_use, _ = world_model_warehouse(
                        ep, beliefs=b_use, ledger=l_use, episode_idx=0, return_trace=True
                    )
                elif self.env_name == "demand":
                    ep, b_use, l_use, _ = world_model_demand(
                        ep, beliefs=b_use, ledger=l_use, episode_idx=0, return_trace=True
                    )
                else:
                    ep, b_use, l_use, _ = world_model_season(
                        ep, beliefs=b_use, ledger=l_use, episode_idx=0, return_trace=True
                    )
                bytes_curve.append(b_use.byte_size())
                rmses.append(round(l_use.rmse, 4))

            elif agent_kind == "expansive_memory":
                # Naive flat memory: inject unweighted historical mean with HUGE fake confidence (stale!)
                b_use = BeliefStore(env=self.env_name)
                l_use = SurpriseLedger(threshold=1.5)
                if self.env_name == "warehouse" and exp_bias_amb_hist:
                    ba = b_use.ensure_regime("weather_bias_ambient", 1.0, 0.002)
                    bc = b_use.ensure_regime("weather_bias_cold", 1.0, 0.002)
                    ba.mean = sum(exp_bias_amb_hist) / len(exp_bias_amb_hist)
                    bc.mean = sum(exp_bias_cold_hist) / len(exp_bias_cold_hist)
                elif self.env_name == "demand" and exp_elast_hist:
                    eb = b_use.ensure_regime("global_elast_mult", 1.0, 0.002)
                    eb.mean = sum(exp_elast_hist) / len(exp_elast_hist)
                elif self.env_name == "season" and exp_mem_hist:
                    mb = b_use.ensure_regime("memory_strength", 1.0, 0.002)
                    mb.mean = sum(exp_mem_hist) / len(exp_mem_hist)

                if self.env_name == "warehouse":
                    ep, b_use, l_use, _ = world_model_warehouse(
                        ep, beliefs=b_use, ledger=l_use, episode_idx=ep_idx, return_trace=True
                    )
                    exp_bias_amb_hist.append(b_use.regime["weather_bias_ambient"].mean)
                    exp_bias_cold_hist.append(b_use.regime["weather_bias_cold"].mean)
                elif self.env_name == "demand":
                    ep, b_use, l_use, _ = world_model_demand(
                        ep, beliefs=b_use, ledger=l_use, episode_idx=ep_idx, return_trace=True
                    )
                    exp_elast_hist.append(b_use.regime["global_elast_mult"].mean)
                else:
                    ep, b_use, l_use, _ = world_model_season(
                        ep, beliefs=b_use, ledger=l_use, episode_idx=ep_idx, return_trace=True
                    )
                    exp_mem_hist.append(b_use.regime["memory_strength"].mean)

                # Append FULL raw episode history + public telemetry (expansive prose/JSON dump!)
                hist_obj = ep.sales_history() if hasattr(ep, "sales_history") else getattr(ep, "history", [])
                raw_log.append({
                    "episode": ep_idx,
                    "public": ep.public(),
                    "history": hist_obj,
                    "telemetry": getattr(ep, "telemetry", []),
                })
                bytes_curve.append(len(json.dumps(raw_log, separators=(",", ":")).encode("utf-8")))
                rmses.append(round(l_use.rmse, 4))

            else:  # symbolic_world_model
                # Keep compact typedBeliefStore across episodes; apply modest drift between episodes
                # so beliefs stay adaptable without forgetting!
                if ep_idx > 1 or self.shadow_episodes > 0:
                    if self.env_name == "warehouse":
                        beliefs.ensure_regime("weather_bias_ambient", 1.0, 0.06).apply_drift(0.005)
                        beliefs.ensure_regime("weather_bias_cold", 1.0, 0.06).apply_drift(0.005)
                    elif self.env_name == "demand":
                        beliefs.ensure_regime("global_elast_mult", 1.0, 0.12).apply_drift(0.015)
                    else:
                        beliefs.ensure_regime("memory_strength", 1.0, 0.35).apply_drift(0.04)

                if self.env_name == "warehouse":
                    ep, beliefs, ledger, _ = world_model_warehouse(
                        ep, beliefs=beliefs, ledger=ledger, episode_idx=ep_idx, return_trace=True
                    )
                elif self.env_name == "demand":
                    ep, beliefs, ledger, _ = world_model_demand(
                        ep, beliefs=beliefs, ledger=ledger, episode_idx=ep_idx, return_trace=True
                    )
                else:
                    ep, beliefs, ledger, _ = world_model_season(
                        ep, beliefs=beliefs, ledger=ledger, episode_idx=ep_idx, return_trace=True
                    )
                shifts_detected = ledger.regime_shifts_detected
                bytes_curve.append(beliefs.byte_size() + ledger.byte_size())
                rmses.append(round(ledger.rmse, 4))

            scores.append(float(ep.result()["score"]))

        return {
            "world_seed": self.world_seed,
            "agent": agent_kind,
            "scores": [round(x, 4) for x in scores],
            "rmses": rmses,
            "bytes": bytes_curve,
            "regime_shifts_detected": shifts_detected,
        }


def run_continual_benchmark(env_name: str, seeds: list[int], mode: str = "stationary",
                            n_episodes: int = 5, shadow_episodes: int = 0,
                            workers: int = 4) -> dict:
    """Run all 3 architectures across `seeds` and return aggregated curves & compression stats."""
    agents = ("stateless", "expansive_memory", "symbolic_world_model")

    def _run_seed(ws: int) -> dict:
        cw = ContinualWorld(env_name, ws, n_episodes=n_episodes, mode=mode, shadow_episodes=shadow_episodes)
        return {ag: cw.run_agent(ag) for ag in agents}

    with ThreadPoolExecutor(max_workers=max(1, min(workers, 4))) as ex:
        all_rows = list(ex.map(_run_seed, seeds))

    summary = {}
    for ag in agents:
        ep_means = []
        ep_ses = []
        rmse_means = []
        byte_means = []
        for k in range(n_episodes):
            sc_k = [r[ag]["scores"][k] for r in all_rows]
            rm_k = [r[ag]["rmses"][k] for r in all_rows]
            bt_k = [r[ag]["bytes"][k] for r in all_rows]
            ep_means.append(round(statistics.fmean(sc_k), 4))
            ep_ses.append(round(_se(sc_k), 4))
            rmse_means.append(round(statistics.fmean(rm_k), 4))
            byte_means.append(int(round(statistics.fmean(bt_k))))
        ep45 = [statistics.fmean(r[ag]["scores"][3:]) for r in all_rows] if n_episodes >= 4 else ep_means
        ep1 = [r[ag]["scores"][0] for r in all_rows]
        summary[ag] = {
            "ep_means": ep_means,
            "ep_ses": ep_ses,
            "rmse_means": rmse_means,
            "byte_means": byte_means,
            "overall_mean": round(statistics.fmean(ep_means), 4),
            "ep1_mean": round(statistics.fmean(ep1), 4),
            "ep4_5_mean": round(statistics.fmean(ep45), 4),
            "final_bytes": byte_means[-1],
            "mean_shifts_detected": round(statistics.fmean(r[ag]["regime_shifts_detected"] for r in all_rows), 2),
        }

    exp_b = max(1, summary["expansive_memory"]["final_bytes"])
    sym_b = max(1, summary["symbolic_world_model"]["final_bytes"])
    return {
        "env": env_name,
        "mode": mode,
        "n_worlds": len(seeds),
        "n_episodes": n_episodes,
        "shadow_episodes": shadow_episodes,
        "agents": summary,
        "compression_ratio": round(exp_b / sym_b, 2),
    }
