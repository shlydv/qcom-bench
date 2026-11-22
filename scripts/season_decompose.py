"""Where does the gap between the scripted styles and the planner come from?

    nice -n 19 env PYTHONPATH=src python3 scripts/season_decompose.py --seed 0 --n 300 --workers 4 [--budget 2500]

Every player's score is (profit - zero) / (planner profit - zero) against the hindsight planner (orders =
realised demand), unclipped so that differences add up. Prints the table and the paired differences with
standard errors.
"""
import argparse
import json
import math
import statistics as st
from multiprocessing import Pool

from one_deal.season.decomposition import decompose_seed
from one_deal.season.scenario import generate

ORDER = ("planner_hindsight", "planner_mean_orders", "planner_public_orders", "planner_public_negotiation",
         "planner_squeezer_assortment", "squeezer_mean_orders", "assortment_oracle_only", "squeezer")
DIFFS = (("dice (planner_hindsight - planner_mean_orders)", "planner_hindsight", "planner_mean_orders"),
         ("true mean demand for ordering (b - c)", "planner_mean_orders", "planner_public_orders"),
         ("brand numbers in negotiation (b - d)", "planner_mean_orders", "planner_public_negotiation"),
         ("which products to list (b - e)", "planner_mean_orders", "planner_squeezer_assortment"),
         ("which products to list, squeezer's habits (g - h)", "assortment_oracle_only", "squeezer"),
         ("ordering alone for squeezer (f - h)", "squeezer_mean_orders", "squeezer"))


def one(args):
    seed, budget = args
    return decompose_seed(generate(seed), budget)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--n", type=int, default=300)
    ap.add_argument("--budget", type=int, default=2500)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--save", default=None)
    a = ap.parse_args()
    with Pool(min(4, a.workers)) as pool:
        rows = pool.map(one, [(a.seed + i, a.budget) for i in range(a.n)], chunksize=2)
    if a.save:
        json.dump(rows, open(a.save, "w"))
    sc = {k: [(r[k] - r["zero"]) / max(1.0, r["planner_hindsight"] - r["zero"]) for r in rows] for k in ORDER}
    print(f"seeds {a.seed}..{a.seed + a.n - 1}, planner budget {a.budget}; score vs the hindsight planner")
    for k in ORDER:
        print(f"  {k:<30}{st.mean(sc[k]):7.3f}")
    print("differences (mean, se):")
    for name, x, y in DIFFS:
        d = [p - q for p, q in zip(sc[x], sc[y])]
        print(f"  {name:<52}{st.mean(d):+.3f}  (se {st.pstdev(d) / math.sqrt(len(d)):.3f})")


if __name__ == "__main__":
    main()
