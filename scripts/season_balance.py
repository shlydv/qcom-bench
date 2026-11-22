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


THREE = ("squeezer", "relationship", "early_bettor")
READERS = ("regime_reader", "regime_reader_shuffled", "regime_oracle_chooser")


def _reader_seed(args):
    """Scores of the three fixed styles and the three regime players on one seed (the planner at `budget`),
    plus the style each reader picked (read off the same rule the players use)."""
    seed, budget = args
    from one_deal.season.strategies import regime_oracle_pick, regime_reader_pick
    sc = generate(seed)
    pp = plan_season(sc, budget)[1]
    pl = all_players()
    out = {n: pl[n](SeasonEpisode(sc)).result(planner_profit=pp)["score"] for n in THREE + READERS}
    out["pick"] = {"regime_reader": regime_reader_pick(sc.history),
                   "regime_reader_shuffled": regime_reader_pick(generate(seed + 1).history),
                   "regime_oracle_chooser": regime_oracle_pick(sc)}
    return out


def reader_report(n, seed, workers, budget):
    """The regime-reading table: fixed styles, reader, shuffled reader, oracle chooser, hindsight best of
    three; how often each reader picks each style and how often that pick was the seed's best of three."""
    jobs = [(seed + i, budget) for i in range(n)]
    with Pool(max(1, workers)) as pool:
        rows = pool.map(_reader_seed, jobs, chunksize=2)
    mean = {k: st.mean(r[k] for r in rows) for k in THREE + READERS}
    hind = [max(r[k] for k in THREE) for r in rows]
    best = max(THREE, key=lambda k: mean[k])
    print(f"\nREGIME READING (seeds {seed}..{seed + n - 1}, planner budget {budget})")
    for k in THREE:
        print(f"  {k:<24}{mean[k]:.3f}")
    print(f"  {'best fixed (' + best + ')':<24}{mean[best]:.3f}")

    def line(name, vals):
        d = [v - r[best] for v, r in zip(vals, rows)]
        se = st.pstdev(d) / max(1, len(d) - 1) ** 0.5
        print(f"  {name:<24}{st.mean(vals):.3f}   vs best fixed {st.mean(d):+.3f} (se {se:.3f})")
    for k in READERS:
        line(k, [r[k] for r in rows])
    line("hindsight_best_of_three", hind)
    for k in READERS:
        picks = {s: [r for r in rows if r["pick"][k] == s] for s in THREE}
        print(f"  picks of {k}:")
        for s in THREE:
            sub = picks[s]
            right = sum(r[s] >= max(r[x] for x in THREE) - 1e-12 for r in sub)
            print(f"    {s:<14} {len(sub) / n:6.1%} of seeds   pick was the seed's best of three "
                  f"{(right / len(sub)) if sub else float('nan'):.1%}   mean score when picked "
                  f"{st.mean(r[s] for r in sub) if sub else float('nan'):.3f}")
    print("  share of seeds where each fixed style is the best of three: "
          + ", ".join(f"{s} {sum(r[s] >= max(r[x] for x in THREE) - 1e-12 for r in rows) / n:.1%}" for s in THREE))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=1000)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--luck", type=int, default=0, help="scenarios for the luck check (0 = skip)")
    ap.add_argument("--redraws", type=int, default=8)
    ap.add_argument("--readers", action="store_true",
                    help="print only the regime-reading table (fixed styles, readers, hindsight) and exit")
    ap.add_argument("--budget", type=int, default=2500, help="planner budget for --readers")
    a = ap.parse_args()
    if a.readers:
        reader_report(a.n, a.seed, a.workers, a.budget)
        return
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
    reader_report(a.n, a.seed, a.workers, a.budget)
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
