"""Shelf calibration report: every scripted player plus the five calibration targets.

    PYTHONPATH=src python scripts/shelf_calibrate.py --n 2000 --seed 0
"""

from __future__ import annotations

import argparse
import statistics as st
import sys
import time
from collections import Counter

from one_deal.cli import format_shelf_table, run_shelf_baselines
from one_deal.shelf.baselines import SHELF_BASELINES, oracle
from one_deal.shelf.env import ShelfEpisode
from one_deal.shelf.oracle import profile, solve
from one_deal.shelf.scenario import generate


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args(argv)
    t0 = time.time()
    rows, extras = run_shelf_baselines(a.n, a.seed)
    t_players = time.time() - t0
    print(format_shelf_table(rows, a.n, a.seed, extras))
    print(f"\nall {len(SHELF_BASELINES)} players on {a.n} seeds: {t_players:.0f} s")
    m = {r["player"]: r["mean"] for r in rows}

    beat, filled, uneven, m30, splits, replay = [], Counter(), 0, [], Counter(), []
    for i in range(a.n):
        s = generate(a.seed + i)
        beat.append(sum(profile(s, pid, s.product(pid).Q)[-1] > s.filler_profit
                        for pid in s.product_ids) / s.n_products)
        pl = s.plan
        filled[pl.slots_filled] += 1
        ns = sorted(pl.messages.values())
        splits[tuple(ns)] += 1
        uneven += len(set(ns)) > 1
        gap = pl.profit - s.baseline_profit
        m30.append((solve(s, 30).profit - s.baseline_profit) / gap)
        replay.append(oracle(ShelfEpisode(s)).result()["score"])
    n = a.n
    unfilled = 1 - filled[5] / n
    print("\nCALIBRATION TARGETS")
    print(f"1. accept_list_top {m['accept_list_top']:.3f} (target <= -0.2); best no-negotiation "
          f"max(accept_list_if_better {m['accept_list_if_better']:.3f}, accept_list_best "
          f"{m['accept_list_best']:.3f}) (target <= ~0.15)")
    print(f"2. products beating the filler at best terms (6 rounds, standalone units): "
          f"{100 * st.fmean(beat):.1f}% (target 55-70%); oracle leaves >= 1 slot to the filler in "
          f"{100 * unfilled:.1f}% of seeds (target 10-25%)")
    unf = [k for k in ("haggle_even", "explore_then_commit", "explore_narrow", "ladder_even", "accept_list_best",
                       "accept_list_if_better", "accept_list_top", "all_filler")]
    best_u = max(unf, key=lambda k: m[k])
    print(f"3. best uninformed {best_u} {m[best_u]:.3f} (target <= ~0.55); gap to accept_list_top "
          f"{m[best_u] - m['accept_list_top']:.3f}, to accept_list_best "
          f"{m[best_u] - m['accept_list_best']:.3f}, to haggle_even {m[best_u] - m['haggle_even']:.3f} "
          f"(target >= 0.3)")
    print(f"4. negotiation 1 - oracle_assortment_naive_terms = {1 - m['oracle_assortment_naive_terms']:.3f}; "
          f"allocation: naive_assortment_oracle_split - naive_assortment_oracle_terms = "
          f"{m['naive_assortment_oracle_split'] - m['naive_assortment_oracle_terms']:.3f}, "
          f"1 - oracle_even_split = {1 - m['oracle_even_split']:.3f}; assortment: "
          f"1 - naive_assortment_oracle_split = {1 - m['naive_assortment_oracle_split']:.3f}, "
          f"oracle_even_split - naive_assortment_oracle_terms = "
          f"{m['oracle_even_split'] - m['naive_assortment_oracle_terms']:.3f}; interactions: "
          f"1 - ignore_interactions = {1 - m['ignore_interactions']:.3f} (targets >= ~0.1, >= ~0.05)")
    print(f"5. oracle at M=30 / oracle at M=20, in score units: mean {st.fmean(m30):.3f}, median "
          f"{st.median(m30):.3f}; oracle split uneven across listed brands in {100 * uneven / n:.1f}% "
          f"of seeds")
    print(f"\noracle replay through the engine: min {min(replay):.4f}, mean {st.fmean(replay):.4f}")
    print("oracle slots filled: " + ", ".join(f"{k}: {100 * v / n:.1f}%" for k, v in sorted(filled.items())))
    print("oracle message splits (sorted), top 12: " + "; ".join(
        f"{k} {100 * v / n:.1f}%" for k, v in splits.most_common(12)))
    print(f"total time {time.time() - t0:.0f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
