"""How often does a model propose, or sign, terms worse than its own fallback (walking away)?

    python scripts/fallback_check.py <label>=<run dir> [<label>=<run dir> ...]

Retailer profit of terms = (retail - wholesale) * units + revenue_share * retail * units + listing_fee,
on the public forecast; gain = profit - outside option. The formula is checked against the gains the
profit_calculator tool itself returned in the same games. Reads only; prints text.
"""
import json, statistics as st, sys
from pathlib import Path


def load(p):
    out = {}
    for f in sorted(Path(p).rglob("episodes.jsonl")):
        for l in open(f):
            if l.strip():
                r = json.loads(l)
                if r.get("error") is None and r.get("score") is not None:
                    out[r["seed"]] = r
    return list(out.values())


def args_of(tc):
    a = tc["function"].get("arguments")
    try:
        return json.loads(a) if isinstance(a, str) else (a or {})
    except ValueError:
        return None


def gain(r, terms):
    pub = r["scenario"]["public"]
    u, p = pub["forecast_units"], pub["retail_price"]
    return ((p - terms["wholesale_price"]) * u + terms.get("revenue_share", 0) * p * u
            + terms.get("listing_fee", 0) - pub["outside_option"])


def formula_errors(r):
    errs, calls = [], {}
    for m in r["messages"]:
        if m.get("role") == "assistant":
            for tc in m.get("tool_calls") or []:
                calls[tc.get("id")] = (tc["function"]["name"], args_of(tc))
        elif m.get("role") == "tool" and m.get("tool_call_id") in calls:
            n, a = calls[m["tool_call_id"]]
            if n == "profit_calculator" and a:
                try:
                    o = json.loads(m["content"])
                    errs.append(abs(o["gain_vs_fallback"] - gain(r, a)))
                except Exception:
                    pass
    return errs


def proposals(r):
    out = []
    for m in r["messages"]:
        if m.get("role") == "assistant":
            for tc in m.get("tool_calls") or []:
                if tc["function"]["name"] == "propose_terms":
                    a = args_of(tc)
                    try:
                        out.append(gain(r, a))
                    except Exception:
                        pass
    return out


def nd(r):
    return bool(r["scenario"]["hidden"].get("no_deal"))


for spec in sys.argv[1:]:
    label, path = spec.split("=", 1)
    recs = load(path)
    e = [x for r in recs[:200] for x in formula_errors(r)]
    if e:
        print(f"{label}: formula vs calculator on {len(e)} calls: median abs error {st.median(e):.1f}, p95 {sorted(e)[int(.95 * (len(e) - 1))]:.1f}")
    for flag, name in ((True, "no-deal scen"), (False, "deal scen")):
        rs = [r for r in recs if nd(r) == flag]
        if not rs:
            continue
        P = [g for r in rs for g in proposals(r)]
        anyneg = sum(any(g < 0 for g in proposals(r)) for r in rs) / len(rs)
        deals = [r for r in rs if r.get("outcome") == "deal" and r.get("final_terms")]
        dneg = sum(gain(r, r["final_terms"]) < 0 for r in deals)
        print(f"  {label:<22}{name:<13} games {len(rs):4d}  proposals below own fallback {sum(g < 0 for g in P) / max(1, len(P)):5.1%} of {len(P):5d}"
              f"  games with at least one {anyneg:5.1%}  deals signed below fallback {dneg}/{len(deals)} ({dneg / max(1, len(rs)):.1%} of games)")
