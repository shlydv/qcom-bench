"""Round-2 (self-play) readout from the per-game files of a downloaded Kaggle run.

    python scripts/selfplay_readout.py kaggle/results/one-deal-selfplay-v1

Recomputes the arm means and same-seed gaps from the game records, then describes how the arms play
and how the `best` and `random` training sets differ. Reads only; prints text.
"""
import json, statistics as st, sys
from collections import Counter, defaultdict
from pathlib import Path

root = Path(sys.argv[1])
HELDOUT = "impatient"


def load(p):
    out = []
    for f in sorted(Path(p).rglob("episodes.jsonl")):
        for line in open(f):
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def scored(recs):
    """one scored record per seed (the last one wins, as in the reports)"""
    by = {}
    for r in recs:
        if r.get("error") is None and r.get("score") is not None:
            by[r["seed"]] = r
    return by


def mse(xs):
    xs = list(xs)
    if not xs:
        return "n/a"
    se = st.pstdev(xs) / len(xs) ** 0.5 if len(xs) > 1 else 0.0
    return f"{st.fmean(xs):+.3f}±{se:.3f}(n={len(xs)})"


def nd(r):
    return bool(r["scenario"]["hidden"].get("no_deal"))


def style(r):
    return r["scenario"]["hidden"].get("style")


def calls(r, name):
    return (r.get("tool_calls") or {}).get(name, 0)


def behaviour(recs, label):
    n = len(recs)
    if not n:
        return
    deal = [r for r in recs if r.get("outcome") == "deal"]
    out = Counter(r.get("outcome") for r in recs)
    print(f"  {label:<16} n={n} outcomes {dict(out)}  deal rate {len(deal)/n:.1%}  "
          f"messages used {st.fmean(r.get('messages_used') or 0 for r in recs):.2f}  "
          f"proposals {st.fmean(calls(r,'propose_terms') for r in recs):.2f}  "
          f"calculator {st.fmean(calls(r,'profit_calculator') for r in recs):.2f}  "
          f"accept_offer {sum(calls(r,'accept_offer') for r in recs)/n:.2f}  "
          f"walk_away {sum(calls(r,'walk_away') for r in recs)/n:.3f}")
    if deal:
        w = [r["final_terms"]["wholesale_price"] / r["scenario"]["public"]["list_terms"]["wholesale_price"]
             for r in deal if r.get("final_terms")]
        fl = [(r["final_terms"]["wholesale_price"] - r["scenario"]["hidden"]["w_floor"])
              / r["scenario"]["public"]["list_terms"]["wholesale_price"] for r in deal if r.get("final_terms")]
        print(f"  {'':<16} on deals: price / list {st.fmean(w):.3f}   (price - brand floor) / list {st.fmean(fl):+.3f}   "
              f"fee {st.fmean(r['final_terms']['listing_fee'] for r in deal if r.get('final_terms')):.0f}   "
              f"rev share {st.fmean(r['final_terms']['revenue_share'] for r in deal if r.get('final_terms')):.3f}")


print("=" * 20, "1. evaluation arms, recomputed from the game files")
arms = {}
for env in ("styles", "one-deal"):
    for arm in ("s0", "best", "random"):
        d = root / "runs" / env / arm
        if d.exists():
            arms[(env, arm)] = scored(load(d))
for env in ("styles", "one-deal"):
    print(f"== {env}")
    for arm in ("s0", "best", "random"):
        by = arms.get((env, arm))
        if not by:
            continue
        rs = list(by.values())
        line = f"  {arm:<8} all {mse(r['score'] for r in rs)}  deal inst {mse(r['score'] for r in rs if not nd(r))}  no-deal inst {mse(r['score'] for r in rs if nd(r))}"
        if env == "styles":
            line += f"  held-out {mse(r['score'] for r in rs if style(r)==HELDOUT)}  trained styles {mse(r['score'] for r in rs if style(r)!=HELDOUT)}"
        print(line)
    for a, b in (("best", "random"), ("best", "s0"), ("random", "s0")):
        A, B = arms.get((env, a)), arms.get((env, b))
        if not A or not B:
            continue
        common = sorted(set(A) & set(B))
        line = f"  paired {a}-{b}: all {mse(A[s]['score']-B[s]['score'] for s in common)}"
        line += f"  deal inst {mse(A[s]['score']-B[s]['score'] for s in common if not nd(A[s]))}"
        line += f"  no-deal inst {mse(A[s]['score']-B[s]['score'] for s in common if nd(A[s]))}"
        if env == "styles":
            line += f"  held-out {mse(A[s]['score']-B[s]['score'] for s in common if style(A[s])==HELDOUT)}"
        print(line)
    print("  how each arm plays:")
    for arm in ("s0", "best", "random"):
        by = arms.get((env, arm))
        if by:
            rs = list(by.values())
            behaviour(rs, arm)
            behaviour([r for r in rs if nd(r)], arm + " no-deal")
            behaviour([r for r in rs if not nd(r)], arm + " deal")

print("=" * 20, "2. generated games (s0 at temperature 0.8, 4 plays per scenario)")
gen = defaultdict(dict)  # seed -> rep -> record
for rep in sorted((root / "gen" / "styles").glob("rep*")) if (root / "gen" / "styles").exists() else []:
    for s, r in scored(load(rep)).items():
        gen[s][rep.name] = r
full = {s: v for s, v in gen.items() if len(v) >= 2}
if full:
    allsc = [r["score"] for v in full.values() for r in v.values()]
    within = [st.pvariance([r["score"] for r in v.values()]) for v in full.values()]
    means = [st.fmean(r["score"] for r in v.values()) for v in full.values()]
    print(f"  seeds {len(full)}  games {len(allsc)}  mean {st.fmean(allsc):+.3f}  total variance {st.pvariance(allsc):.3f}  "
          f"within-scenario variance {st.fmean(within):.3f} ({st.fmean(within)/st.pvariance(allsc):.0%} of total)  "
          f"between-scenario variance of means {st.pvariance(means):.3f}")
    behaviour([r for v in full.values() for r in v.values()], "all generated")
    for flag, name in ((True, "no-deal seeds"), (False, "deal seeds")):
        vs = [v for v in full.values() if nd(next(iter(v.values()))) == flag]
        if not vs:
            continue
        outs = Counter(tuple(sorted(Counter(r.get("outcome") for r in v.values()).items())) for v in vs)
        same = sum(len({r.get("outcome") for r in v.values()}) == 1 for v in vs)
        print(f"  {name}: {len(vs)} seeds; same outcome in every play {same} ({same/len(vs):.0%}); "
              f"best-of-plays mean {st.fmean(max(r['score'] for r in v.values()) for v in vs):+.3f}  "
              f"mean-of-plays {st.fmean(st.fmean(r['score'] for r in v.values()) for v in vs):+.3f}")
        sc = Counter(r.get("outcome") for v in vs for r in v.values())
        print(f"    outcomes over all plays {dict(sc)};  mean score by outcome "
              + ", ".join(f"{o} {st.fmean(r['score'] for v in vs for r in v.values() if r.get('outcome')==o):+.3f}" for o in sc))

print("=" * 20, "3. the two training sets")
key = {}
for s, v in gen.items():
    for rep, r in v.items():
        key[(rep, s)] = r
for name in ("best", "random"):
    f = root / "data" / f"{name}.jsonl"
    if not f.exists():
        continue
    rows = [json.loads(l) for l in open(f) if l.strip()]
    recs = [key.get((g["teacher"], g["seed"])) for g in rows]
    miss = sum(r is None for r in recs)
    recs = [r for r in recs if r is not None]
    print(f"  {name}: {len(rows)} games, mean score {st.fmean(g['score'] for g in rows):+.3f}, not matched to a game record {miss}")
    behaviour(recs, name + " all")
    behaviour([r for r in recs if nd(r)], name + " no-deal")
    behaviour([r for r in recs if not nd(r)], name + " deal")
