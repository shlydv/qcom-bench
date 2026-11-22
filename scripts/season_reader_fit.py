"""Fit the regime reader's chooser thresholds on the tuning data (scripts/season_reader_data.py output).

Rule form (three estimates: memory m, hit rate h, signal reliability q):
    if h >= T_HIT and q >= T_SIG: style A
    elif m >= T_MEM:              style B
    else:                         style C
Thresholds on decile grids of the feature, styles A, B, C by exhaustive search; objective = mean score
of the chosen styles on the tuning seeds. Run once on estimated features (the reader) and once on the
true regime values (the oracle chooser).

    PYTHONPATH=src python3 scripts/season_reader_fit.py DATA.json
"""
import itertools
import json
import statistics as st
import sys

THREE = ("squeezer", "relationship", "early_bettor")


def features(rows, oracle):
    if oracle:
        return [(r["regime"][0] / 2.0, r["regime"][1], -r["regime"][2]) for r in rows]
    return [(r["est"]["memory"], r["est"]["hit"], r["est"]["signal"]) for r in rows]


def grid(xs):
    s = sorted(xs)
    return sorted({-1e9} | {s[int(len(s) * q / 10)] for q in range(1, 10)} | {1e9})


def fit(rows, oracle):
    F = features(rows, oracle)
    S = [[r["score"][n] for n in THREE] for r in rows]
    gm, gh, gq = (grid([f[i] for f in F]) for i in range(3))
    best = None
    for th, tq, tm in itertools.product(gh, gq, gm):
        inA = [f[1] >= th and f[2] >= tq for f in F]
        inB = [(not a) and f[0] >= tm for a, f in zip(inA, F)]
        sums = {"A": [0.0] * 3, "B": [0.0] * 3, "C": [0.0] * 3}
        for a, b, s in zip(inA, inB, S):
            leaf = sums["A" if a else "B" if b else "C"]
            for k in range(3):
                leaf[k] += s[k]
        pick = {l: max(range(3), key=lambda k: v[k]) for l, v in sums.items()}
        tot = sum(sums[l][pick[l]] for l in sums) / len(rows)
        if best is None or tot > best[0] + 1e-12:
            best = (tot, {"t_hit": th, "t_sig": tq, "t_mem": tm, "A": THREE[pick["A"]], "B": THREE[pick["B"]],
                          "C": THREE[pick["C"]]})
    return best


def apply(rule, f):
    m, h, q = f
    return rule["A"] if h >= rule["t_hit"] and q >= rule["t_sig"] else rule["B"] if m >= rule["t_mem"] else rule["C"]


if __name__ == "__main__":
    rows = json.load(open(sys.argv[1]))
    for oracle in (False, True):
        tot, rule = fit(rows, oracle)
        print("oracle" if oracle else "reader", round(tot, 4), rule)
        # two-fold check inside the tuning seeds
        h1, h2 = rows[::2], rows[1::2]
        cv = []
        for a, b in ((h1, h2), (h2, h1)):
            r = fit(a, oracle)[1]
            cv += [r_["score"][apply(r, f)] for r_, f in zip(b, features(b, oracle))]
        print("   2-fold held-out mean", round(st.mean(cv), 4))
    print("fixed", {n: round(st.mean(r["score"][n] for r in rows), 4) for n in THREE},
          "hindsight", round(st.mean(max(r["score"].values()) for r in rows), 4))
