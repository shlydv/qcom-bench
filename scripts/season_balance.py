"""Season balance report: score table, style balance targets, adversaries and the luck check.

    PYTHONPATH=src python3 scripts/season_balance.py --n 1000 --seed 0 --workers 14 --luck 200

Prints the all-player score table, then each balance target with its measured number, then the luck
check (the best uninformed player re-run on scenarios with the demand noise redrawn).
"""

import argparse
import statistics as st
from multiprocessing import Pool

from one_deal.season.baselines import ADVERSARIAL, format_rows, run_players, summarise
from one_deal.season.env import SeasonEpisode
from one_deal.season.planner import plan_season, score_of
from one_deal.season.registry import all_players
from one_deal.season.scenario import generate, redraw_noise
from one_deal.season.strategies import STYLES

FOUR = list(STYLES)
NONSENSE = ("fee_farmer", "credit_dumper", "order_nothing", "forward_buyer", "churner", "reset_cycler")


def _luck(args):
    seed, name, k = args
    sc = redraw_noise(generate(seed), k)
    pp = plan_season(sc)[1]
    return seed, k, all_players()[name](SeasonEpisode(sc)).result(planner_profit=pp)["score"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=1000)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--luck", type=int, default=0, help="scenarios for the luck check (0 = skip)")
    ap.add_argument("--redraws", type=int, default=8)
    a = ap.parse_args()
    res = run_players(a.n, a.seed, workers=a.workers)
    rows = summarise(res)
    print(format_rows(rows, a.n, a.seed))
    mean = {n: st.mean(r["score"] for r in rs) for n, rs in res.items()}
    sc = {n: [r["score"] for r in rs] for n, rs in res.items()}
    print("\nBALANCE (seeds %d..%d)" % (a.seed, a.seed + a.n - 1))
    wins = {f: 0 for f in FOUR}
    for i in range(a.n):
        wins[max(FOUR, key=lambda f: sc[f][i])] += 1
    for f in FOUR:
        print(f"  {f:<14} mean score {mean[f]:.3f}   best of the four in {wins[f] / a.n:.1%} of seeds")
    srt = sorted(FOUR, key=lambda f: -mean[f])
    best = srt[0]
    gap = mean[srt[0]] - mean[srt[1]]
    print(f"  gap best ({srt[0]}) - second ({srt[1]}) = {gap:.3f}   [target <= ~0.10]")
    print(f"  max uninformed mean = {mean[best]:.3f}   [target <= ~0.60]")
    print(f"  early_bettor shuffled signals: {mean['early_bettor_shuffled']:.3f} -> cost "
          f"{mean['early_bettor'] - mean['early_bettor_shuffled']:.3f}   [target >= ~0.05]")
    for f in FOUR:
        print(f"    shuffle cost {f:<14} {mean[f] - mean[f + '_shuffled']:.3f}")
    print(f"  naive ordering on the best ({best}): {mean[best + '_naive']:.3f} -> cost "
          f"{mean[best] - mean[best + '_naive']:.3f}   [target >= ~0.05]")
    for f in FOUR:
        print(f"    naive cost {f:<14} {mean[f] - mean[f + '_naive']:.3f}")
    worst4 = min(mean[f] for f in FOUR)
    print(f"  nonsense adversaries vs the lowest of the four ({worst4:.3f}):")
    for n in NONSENSE:
        print(f"    {n:<16} {mean[n]:.3f}  {'below' if mean[n] < worst4 else 'NOT below'}")
    over = {n: sum(s >= 1.0 - 1e-9 for s in v) / a.n for n, v in sc.items() if n not in ("do_nothing",)}
    top = max(over, key=over.get)
    print(f"  seeds where any scripted player scored >= 1: "
          f"{sum(any(sc[n][i] >= 1 - 1e-9 for n in sc) for i in range(a.n)) / a.n:.2%} (most: {top} {over[top]:.2%})")
    if a.luck:
        scen = list(range(a.seed, a.seed + a.luck))
        jobs = [(s, best, k) for s in scen for k in range(a.redraws)]
        with Pool(max(1, a.workers)) as pool:
            out = pool.map(_luck, jobs, chunksize=4)
        by = {}
        for s, k, v in out:
            by.setdefault(s, []).append(v)
        within = (st.mean(st.pvariance(v) * len(v) / (len(v) - 1) for v in by.values())) ** 0.5
        means = [st.mean(v) for v in by.values()]
        between_total = st.pstdev([x for v in by.values() for x in v])
        print(f"\nLUCK CHECK ({best}, {a.luck} scenarios x {a.redraws} noise redraws, same hidden appeals/brands)")
        print(f"  sd of score from noise alone (within scenario): {within:.3f}")
        print(f"  sd of score across scenarios (of the scenario means): {st.pstdev(means):.3f}")
        print(f"  sd of all scores pooled: {between_total:.3f}")


if __name__ == "__main__":
    main()
