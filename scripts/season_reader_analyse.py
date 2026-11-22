"""Tables and diagnosis from season_reader_data.py output (no simulation: scores are cached per seed).
    PYTHONPATH=src python3 scripts/season_reader_analyse.py DATA.json"""
import json, statistics as st, sys, math, collections
from one_deal.season.strategies import choose_style, READER_RULE, ORACLE_RULE
T = ("squeezer", "relationship", "early_bettor")
rows = json.load(open(sys.argv[1])); n = len(rows)
def corr(a, b):
    ma, mb = st.mean(a), st.mean(b); d = math.sqrt(sum((x-ma)**2 for x in a)*sum((y-mb)**2 for y in b))
    return sum((x-ma)*(y-mb) for x, y in zip(a, b))/d if d else 0.0
pick = {"regime_reader": [choose_style(r["est"], READER_RULE) for r in rows],
        "regime_reader_shuffled": [choose_style(r["est_next"], READER_RULE) for r in rows],
        "regime_oracle_chooser": [choose_style({"memory": r["regime"][0]/2, "hit": r["regime"][1], "signal": -r["regime"][2]}, ORACLE_RULE) for r in rows]}
mean = {k: st.mean(r["score"][k] for r in rows) for k in T}; best = max(T, key=mean.get)
print(f"n={n}; fixed:", {k: round(v, 3) for k, v in mean.items()}, "best", best)
def show(name, vals):
    d = [v-r["score"][best] for v, r in zip(vals, rows)]
    print(f"  {name:<26}{st.mean(vals):.3f}  vs best fixed {st.mean(d):+.3f} (se {st.pstdev(d)/math.sqrt(n):.3f})")
for k, p in pick.items():
    show(k, [r["score"][s] for r, s in zip(rows, p)])
show("hindsight_best_of_three", [max(r["score"].values()) for r in rows])
isbest = lambda r, s: r["score"][s] >= max(r["score"].values())-1e-12
for k, p in pick.items():
    print(" picks", k)
    for s in T:
        idx = [i for i, x in enumerate(p) if x == s]
        print(f"   {s:<14}{len(idx)/n:6.1%}  best-of-three {sum(isbest(rows[i], s) for i in idx)/max(1,len(idx)):.1%}")
print(" fixed style is best of three:", {s: f"{sum(isbest(r, s) for r in rows)/n:.1%}" for s in T})
# diagnosis
if "redraw_scores" in rows[0] and rows[0]["redraw_scores"]:
    # luck: how much does the per-seed best-minus-second gap / style differences move with demand noise alone
    for a, b in (("squeezer", "relationship"), ("squeezer", "early_bettor"), ("relationship", "early_bettor")):
        d0 = [r["score"][a]-r["score"][b] for r in rows]
        dk = [r["redraw_scores"][0][a]-r["redraw_scores"][0][b] for r in rows]
        print(f" diff {a}-{b}: sd over seeds {st.pstdev(d0):.3f}; corr(same seed, noise redrawn) {corr(d0, dk):.2f}")
    h1 = [max(T, key=lambda s: r["score"][s]) for r in rows]; h2 = [max(T, key=lambda s: r["redraw_scores"][0][s]) for r in rows]
    print(f" winner unchanged after redrawing demand noise: {sum(a==b for a,b in zip(h1,h2))/n:.1%} (chance about 33-40%)")
print(" correlation of per-seed score differences with features (|r| sorted):")
feats = {k: [r["feat"][k] for r in rows] for k in rows[0]["feat"]}
feats.update({"regime_memory": [r["regime"][0] for r in rows], "regime_hit": [r["regime"][1] for r in rows],
              "regime_sigma": [r["regime"][2] for r in rows]})
for s in T: feats[f"launches_listed_{s}"] = [r["launches_listed"][s] for r in rows]
for tgt, f in (("early-squeezer", lambda r: r["score"]["early_bettor"]-r["score"]["squeezer"]),
               ("relationship-squeezer", lambda r: r["score"]["relationship"]-r["score"]["squeezer"]),
               ("best3-mean (spread)", lambda r: max(r["score"].values())-st.mean(r["score"].values()))):
    y = [f(r) for r in rows]
    out = sorted(((abs(corr(v, y)), corr(v, y), k) for k, v in feats.items()), reverse=True)[:5]
    print("  ", tgt, [(k, round(c, 2)) for _, c, k in out])
