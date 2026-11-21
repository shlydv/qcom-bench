"""Command line: baselines table, human play, show brief."""

from __future__ import annotations

import argparse
import statistics
import sys

from .baselines import BASELINES
from .env import Episode
from .scenario import generate


def run_baselines(n: int, seed: int):
    scenarios = [generate(seed + i) for i in range(n)]
    rows = []
    for name, fn in BASELINES.items():
        scores, deals, inst_deal, inst_nodeal = [], 0, [], []
        early, stalled = 0, 0
        by_fc = {"optimistic": [], "pessimistic": [], "near": []}
        for s in scenarios:
            ep = fn(Episode(s))
            sc = ep.score()
            scores.append(sc)
            deals += ep.deal is not None
            early += ep.deal is not None and ep.k < s.K
            stalled += any(i["kind"] == "stall" for i in ep.infos)
            (inst_deal if s.U_R_star - s.V_R > 0 else inst_nodeal).append(sc)
            by_fc[s.forecast].append(sc)
        mean = lambda xs: statistics.fmean(xs) if xs else float("nan")
        rows.append({
            "baseline": name, "mean": mean(scores), "median": statistics.median(scores),
            "deal_rate": deals / n, "early": early / deals if deals else float("nan"),
            "stalled": stalled / n, "share_neg": sum(x < 0 for x in scores) / n,
            "mean_deal_inst": mean(inst_deal), "mean_nodeal_inst": mean(inst_nodeal),
            "opt": mean(by_fc["optimistic"]), "pess": mean(by_fc["pessimistic"]),
            "near": mean(by_fc["near"]),
        })
    n_nodeal = sum(s.U_R_star - s.V_R <= 0 for s in scenarios)
    counts = {f: sum(s.forecast == f for s in scenarios) for f in ("optimistic", "pessimistic", "near")}
    return rows, n_nodeal, counts


def format_table(rows, n, seed, n_nodeal, counts) -> str:
    head = (f"{'baseline':<15}{'mean':>7}{'median':>8}{'deal%':>7}{'early%':>8}{'stall%':>8}{'<0%':>7}"
            f"{'dealInst':>10}{'noDeal':>8}{'optim':>8}{'pessim':>8}{'near':>8}")
    lines = [f"seeds {seed}..{seed + n - 1} (n={n}); no-deal instances: {n_nodeal}; "
             f"brand forecast optimistic/pessimistic/near: "
             f"{counts['optimistic']}/{counts['pessimistic']}/{counts['near']}", head, "-" * len(head)]
    for r in rows:
        lines.append(f"{r['baseline']:<15}{r['mean']:>7.3f}{r['median']:>8.3f}"
                     f"{100 * r['deal_rate']:>6.1f}%{100 * r['early']:>7.1f}%{100 * r['stalled']:>7.1f}%"
                     f"{100 * r['share_neg']:>6.1f}%"
                     f"{r['mean_deal_inst']:>10.3f}{r['mean_nodeal_inst']:>8.3f}"
                     f"{r['opt']:>8.3f}{r['pess']:>8.3f}{r['near']:>8.3f}")
    lines.append("columns: mean/median score; deal% = episodes ending in a deal; early% = share of "
                 "those deals closed before message K; stall% = episodes with at least one "
                 "out-of-ballpark (stalled) proposal; <0% = share of "
                 "episodes scoring below 0; dealInst/noDeal = mean score on deal / no-deal "
                 "instances; optim/pessim/near = mean score by the brand's volume forecast.")
    return "\n".join(lines)


def play(seed: int, inp=input, out=print):
    ep = Episode(seed)
    out(ep.brief())
    while not ep.done:
        out(f"\n--- your message {ep.k + 1} of {ep.s.K} (one line, ending in a JSON action) ---")
        try:
            text = inp("> ")
        except EOFError:
            text = ""
        res = ep.step(text)
        out("\nBRAND: " + res.reply)
    s = ep.s
    out(f"\nSCORE: {ep.score():.3f}   (your gain over outside option: ${ep.gain():,.0f})")
    out("HIDDEN NUMBERS:")
    out(f"  unit cost c = ${s.c:.2f}; brand volume forecast Q_B = {s.Q_B:,} ({s.forecast})")
    out(f"  limits: wholesale floor ${s.w_floor:.2f}, fee cap ${s.F_cap:,.0f}, revenue share cap {s.r_cap:.3f}")
    out(f"  brand list profit A = ${s.A:,.0f}; walk-away V_B = ${s.V_B:,.0f}; beta = {s.beta:.2f}")
    out(f"  holdback g = {s.holdback:.3f} ({s.tone}); ballpark rho = {s.ballpark:.2f} "
        f"(asks with perceived concession above ${s.ballpark_limit:,.0f} stall)")
    out(f"  allowance by engaged rounds n=1..{s.K}: "
        + ", ".join(f"${s.allowance(n):,.0f}" for n in range(1, s.K + 1)))
    out(f"  engaged rounds this game: {ep.brand.n}")
    out(f"  best retailer profit the brand would accept U_R* = ${s.U_R_star:,.0f} "
        f"(outside option ${s.V_R:,.0f}; {'no-deal instance' if s.U_R_star <= s.V_R else 'deal instance'})")
    return ep


def main(argv=None):
    ap = argparse.ArgumentParser(prog="one_deal")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("baselines")
    b.add_argument("--n", type=int, default=2000)
    b.add_argument("--seed", type=int, default=0)
    pl = sub.add_parser("play")
    pl.add_argument("--seed", type=int, default=0)
    sh = sub.add_parser("show")
    sh.add_argument("--seed", type=int, default=0)
    a = ap.parse_args(argv)
    if a.cmd == "baselines":
        rows, n_nodeal, counts = run_baselines(a.n, a.seed)
        print(format_table(rows, a.n, a.seed, n_nodeal, counts))
    elif a.cmd == "play":
        play(a.seed)
    else:
        print(Episode(a.seed).brief())
    return 0


if __name__ == "__main__":
    sys.exit(main())
