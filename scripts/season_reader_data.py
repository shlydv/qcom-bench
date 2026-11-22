"""Collect, per seed: the planner profit, the three fixed styles' scores, the true regime and the
public-history estimates. Writes JSON (used to fit the reader's thresholds and by season_balance.py).

    PYTHONPATH=src python3 scripts/season_reader_data.py --seed 10000 --n 200 --budget 700 --workers 10 --out FILE
"""
import argparse
import json
from multiprocessing import Pool

from one_deal.season.env import SeasonEpisode
from one_deal.season.planner import plan_season
from one_deal.season.scenario import generate, redraw_noise
from one_deal.season.strategies import make_player, history_estimates

THREE = ("squeezer", "relationship", "early_bettor")


def features(sc):
    """Public and hidden scenario features, for the diagnosis of what decides the winning style."""
    L = [p for p in sc.products if p.launch]
    cnt = lambda k: sum(p.kind == k for p in L)  # noqa: E731
    return {"price_level": sc.price_level, "volume_level": sc.volume_level, "festival": sc.festival_period,
            "n_hit": cnt("hit"), "n_flop": cnt("flop"), "n_ok": cnt("ok"),
            "n_national": sum(p.archetype == "national" for p in sc.products),
            "n_challenger": sum(p.archetype == "challenger" for p in sc.products),
            "filler_rel": sc.filler_profit / max(1.0, max((p.p - p.w0) * p.house_mid for p in sc.products)),
            "launch_share_top5_mid": sum(p.launch for p in sorted(sc.products, key=lambda p: -p.house_mid)[:5]),
            "n_fest_seg": sum(u > 1.0 for u in sc.festival_uplift)}


def one(args):
    seed, budget, redraws = args
    sc = generate(seed)
    pp = plan_season(sc, budget)[1]
    row = {"seed": seed, "regime": [sc.memory_strength, sc.hit_share, sc.signal_sigma],
           "est": history_estimates(sc.history), "est_next": history_estimates(generate(seed + 1).history)}
    row["feat"] = features(sc)
    row["score"], row["launches_listed"] = {}, {}
    for n in THREE:
        r = make_player(n)(SeasonEpisode(sc)).result(planner_profit=pp)
        row["score"][n] = r["score"]
        row["launches_listed"][n] = sum(sc.product(d["pid"]).launch for d in r["deals"] if d["review"] == 1)
    row["redraw_scores"] = []      # same scenario, demand noise redrawn: luck-only variation of each style
    for k in range(redraws):
        sck = redraw_noise(sc, k)
        ppk = plan_season(sck, budget)[1]
        row["redraw_scores"].append({n: make_player(n)(SeasonEpisode(sck)).result(planner_profit=ppk)["score"]
                                     for n in THREE})
    return row


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--budget", type=int, default=2500)
    ap.add_argument("--redraws", type=int, default=0)
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    jobs = [(a.seed + i, a.budget, a.redraws) for i in range(a.n)]
    with Pool(a.workers) as pool:
        rows = pool.map(one, jobs, chunksize=2)
    json.dump(rows, open(a.out, "w"))


if __name__ == "__main__":
    main()
