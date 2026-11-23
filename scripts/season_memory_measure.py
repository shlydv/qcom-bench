"""Measure brand memory after ordinary deals, and score the styles, under overridable memory constants.

    PYTHONPATH=src nice -n 19 python3 scripts/season_memory_measure.py --seed 10000 --n 200 [--set GW_STEP=0.15 ...]
        [--scores --budget 700 --workers 4]

Memory part: squeezer is played on each seed; at every review after the first, for every brand that
opens with a renewal offer, the brand's goodwill G, the reopening share, whether it is cold
(G <= GW_COOL) and whether its renewal offer is back at full list terms (when the previous deal was not already at list terms) are recorded. Reported for review 2
(after review-1 deals) overall and by memory-strength tertile, and for review 3 split by whether the
brand's review-1 and review-2 deals were both squeezed (surplus share <= GW_SQUEEZED).
Score part (--scores): the four styles, pool_dumper, the adversaries and the shuffled / naive variants on the
same seeds against the reference planner (the budget is a flag), for balance targets 4-6.
"""
import argparse
import statistics as st
from multiprocessing import Pool

from one_deal.season import brand as B
from one_deal.season import env as E
from one_deal.season.scenario import generate

SETTABLE = ("GW_STEP", "GW_SQUEEZED", "GW_SURPLUS_GOOD", "GW_COOL", "GW_ROOM", "REOPEN_HEALTHY", "REOPEN_MAX",
            "REOPEN_COLD", "REOPEN_CAP")


def apply_overrides(ov: dict):
    for k, v in ov.items():
        if k not in SETTABLE:
            raise SystemExit(f"{k} is not a memory constant I may move: {', '.join(SETTABLE)}")
        for mod in (B, E):
            if hasattr(mod, k):
                setattr(mod, k, float(v))


class Snap(E.SeasonEpisode):
    def __init__(self, sc):
        self.snaps = {}
        super().__init__(sc)

    def _open_review(self):
        super()._open_review()
        rows = {}
        for pid, tk in self.talks.items():
            if tk.renewal:
                m = self.mem[pid]
                rows[pid] = {"G": m.G, "reopen": tk.reopen, "cold": m.G <= B.GW_COOL,
                             "s": m.last_surplus, "tough": m.tough,
                             "full": tk.opening == tk.list_terms and m.last_deal != tk.list_terms,
                             "back": 1 - (1 - m.tough) * (1 - tk.reopen), "near": tk.reopen >= 0.95}
        self.snaps[self.review] = rows


def snap_one(seed):
    from one_deal.season.strategies import make_player
    sc = generate(seed)
    ep = make_player("squeezer")(Snap(sc))
    return {"seed": seed, "m": sc.memory_strength, "r2": ep.snaps.get(2, {}), "r3": ep.snaps.get(3, {})}


def _q(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p * len(xs)))] if xs else float("nan")


def summarise(rows, label):
    cells = [r for row in rows for r in row.values()]
    if not cells:
        return f"  {label:<18} n=0"
    n = len(cells)
    return (f"  {label:<18} n={n:<4} cold {sum(c['cold'] for c in cells) / n:6.1%}   reopen mean "
            f"{st.mean(c['reopen'] for c in cells):.3f} p90 {_q([c['reopen'] for c in cells], 0.9):.3f}   "
            f"full list {sum(c['full'] for c in cells) / n:6.1%} (reopen >= 0.95: {sum(c['near'] for c in cells) / n:5.1%})   (back incl. hit leverage: mean "
            f"{st.mean(c['back'] for c in cells):.3f})   mean surplus share left {st.mean(c['s'] for c in cells):.2f}")


def memory_report(seeds):
    data = [snap_one(s) for s in seeds]
    out = ["MEMORY after squeezer's review-1 deals (renewal offers at review 2), seeds "
           f"{seeds[0]}..{seeds[-1]}"]
    out.append(summarise([d["r2"] for d in data], "all"))
    for lab, lo, hi in (("memory < 0.67", 0, 0.667), ("0.67 <= m < 1.33", 0.667, 1.333), ("m >= 1.33", 1.333, 9)):
        out.append(summarise([d["r2"] for d in data if lo <= d["m"] < hi], lab))
    cells = [r for d in data for r in d["r2"].values()]
    sq = [c for c in cells if c["s"] <= B.GW_SQUEEZED]
    out.append(f"  renewals whose deal left <= {B.GW_SQUEEZED:.2f} of the room: {len(sq) / max(1, len(cells)):.1%} of "
               f"renewals; of those cold {sum(c['cold'] for c in sq) / max(1, len(sq)):.1%}")
    out.append("MEMORY at review 3 (renewals), by how many of the brand's last two deals were squeezed:")
    for lab, test in (("both squeezed", lambda a, b: a and b), ("one squeezed", lambda a, b: a != b)):
        cs = []
        for d in data:
            for pid, c3 in d["r3"].items():
                c2 = d["r2"].get(pid)
                if c2 is None:
                    continue
                # the review-3 renewal's last deal is the review-2 deal (s); the review-1 deal is in r2["s"]
                if test(c2["s"] <= B.GW_SQUEEZED, c3["s"] <= B.GW_SQUEEZED):
                    cs.append(c3)
        n = len(cs)
        if n:
            out.append(f"  {lab:<18} n={n:<4} cold {sum(c['cold'] for c in cs) / n:6.1%}   reopen mean "
                       f"{st.mean(c['reopen'] for c in cs):.3f}   full list {sum(c['full'] for c in cs) / n:6.1%}")
    return "\n".join(out)


# ---------------------------------------------------------------- scores
NAMES = ("squeezer", "relationship", "early_bettor", "trial_and_cut", "pool_dumper", "goodwill_gamer", "hoarder",
         "simple_haggler", "fee_farmer", "credit_dumper", "order_nothing", "forward_buyer", "churner",
         "reset_cycler", "goodwill_farmer", "list_terms_top5", "early_bettor_shuffled", "early_bettor_naive",
         "squeezer_naive", "squeezer_shuffled", "regime_reader")


def _init(ov):
    apply_overrides(ov)


def score_one(args):
    seed, budget = args
    from one_deal.season.env import SeasonEpisode
    from one_deal.season.planner import plan_season
    from one_deal.season.registry import all_players
    sc = generate(seed)
    pp = plan_season(sc, budget)[1]
    pl = all_players()
    return {n: pl[n](SeasonEpisode(sc)).result(planner_profit=pp)["score"] for n in NAMES}


def score_report(seeds, budget, workers, ov):
    with Pool(workers, initializer=_init, initargs=(ov,)) as pool:
        rows = pool.map(score_one, [(s, budget) for s in seeds], chunksize=2)
    mean = {n: st.mean(r[n] for r in rows) for n in NAMES}
    four = ("squeezer", "relationship", "early_bettor", "trial_and_cut")
    srt = sorted(four, key=lambda n: -mean[n])
    wins = {n: sum(max(four, key=lambda f: r[f]) == n for r in rows) / len(rows) for n in four}
    nons = ("fee_farmer", "credit_dumper", "order_nothing", "forward_buyer", "churner", "reset_cycler")
    low = min(mean[n] for n in four)
    out = [f"SCORES seeds {seeds[0]}..{seeds[-1]} (planner budget {budget})"]
    out.append("  four: " + "  ".join(f"{n} {mean[n]:.3f} (best in {wins[n]:.0%})" for n in four))
    out.append(f"  [4] pool_dumper {mean['pool_dumper']:.3f} vs squeezer {mean['squeezer']:.3f}: "
               f"{'ok' if mean['pool_dumper'] <= mean['squeezer'] else 'ABOVE'}")
    out.append(f"  [5] gap best-second {mean[srt[0]] - mean[srt[1]]:.3f} ({srt[0]} - {srt[1]})")
    out.append("  [6] nonsense below lowest four (" + f"{low:.3f}): " + ", ".join(
        f"{n} {mean[n]:.3f}{'' if mean[n] < low else ' NOT BELOW'}" for n in nons))
    out.append(f"      shuffle cost early_bettor {mean['early_bettor'] - mean['early_bettor_shuffled']:.3f}   naive cost "
               f"early_bettor {mean['early_bettor'] - mean['early_bettor_naive']:.3f}, squeezer "
               f"{mean['squeezer'] - mean['squeezer_naive']:.3f}")
    out.append("      any player at >= 1 on some seed: " + str(sum(any(r[n] >= 1 - 1e-9 for n in NAMES) for r in rows)))
    out.append("  others: " + "  ".join(f"{n} {mean[n]:.3f}" for n in ("goodwill_gamer", "hoarder", "simple_haggler",
                                                                       "goodwill_farmer", "list_terms_top5",
                                                                       "regime_reader")))
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=10000)
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--set", action="append", default=[], metavar="NAME=VALUE")
    ap.add_argument("--scores", action="store_true")
    ap.add_argument("--budget", type=int, default=700)
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args()
    ov = dict(x.split("=") for x in a.set)
    apply_overrides(ov)
    print("constants:", {k: getattr(B, k) for k in SETTABLE}, "overrides:", ov or "none")
    seeds = list(range(a.seed, a.seed + a.n))
    print(memory_report(seeds))
    if a.scores:
        print(score_report(seeds, a.budget, min(4, a.workers), ov))


if __name__ == "__main__":
    main()
