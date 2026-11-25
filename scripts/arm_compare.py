"""Compare evaluation arms game by game on the same seeds.

    python scripts/arm_compare.py <env> <base label>=<run dir> <label>=<run dir> [<label>=<run dir> ...]

Each run dir holds episodes.jsonl files of one arm on one environment (shards and a merged copy may both
be there: one scored record per seed is kept). Prints each arm's mean, the same-seed gap to the base arm
with its standard error (std / sqrt(n)), how each arm ends its games, and where it writes reasoning.
Reads only; prints text.
"""
import json, statistics as st, sys
from collections import Counter
from pathlib import Path

HELDOUT = "impatient"


def load(p):
    by = {}
    for f in sorted(Path(p).rglob("episodes.jsonl")):
        for line in open(f):
            if line.strip():
                r = json.loads(line)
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


def gain(r, terms):
    pub = r["scenario"]["public"]
    u, p = pub["forecast_units"], pub["retail_price"]
    return ((p - terms["wholesale_price"]) * u + terms.get("revenue_share", 0) * p * u
            + terms.get("listing_fee", 0) - pub["outside_option"])


def walked(r):
    return (r.get("tool_calls") or {}).get("walk_away", 0) > 0


env = sys.argv[1]
arms = {}
for spec in sys.argv[2:]:
    label, path = spec.split("=", 1)
    arms[label] = load(path)
base = next(iter(arms))
has_styles = any(style(r) for r in arms[base].values())

print(f"== {env}: mean score per arm")
for label, by in arms.items():
    rs = list(by.values())
    line = (f"  {label:<10} all {mse(r['score'] for r in rs)}  deal scen {mse(r['score'] for r in rs if not nd(r))}"
            f"  no-deal scen {mse(r['score'] for r in rs if nd(r))}")
    if has_styles:
        line += (f"  held-out style {mse(r['score'] for r in rs if style(r) == HELDOUT)}"
                 f"  trained styles {mse(r['score'] for r in rs if style(r) != HELDOUT)}")
    print(line)

print(f"== {env}: same-seed gap to {base}")
B = arms[base]
for label, A in arms.items():
    if label == base:
        continue
    common = sorted(set(A) & set(B))
    d = lambda keep: mse(A[s]["score"] - B[s]["score"] for s in common if keep(B[s]))
    line = f"  {label:<10} all {d(lambda r: True)}  deal scen {d(lambda r: not nd(r))}  no-deal scen {d(nd)}"
    if has_styles:
        line += f"  held-out style {d(lambda r: style(r) == HELDOUT)}  trained styles {d(lambda r: style(r) != HELDOUT)}"
    print(line)

print(f"== {env}: how the games end")
for label, by in arms.items():
    for flag, name in ((True, "no-deal scen"), (False, "deal scen")):
        rs = [r for r in by.values() if nd(r) == flag]
        if not rs:
            continue
        n = len(rs)
        deals = [r for r in rs if r.get("outcome") == "deal" and r.get("final_terms")]
        below = sum(gain(r, r["final_terms"]) < 0 for r in deals)
        w = sum(walked(r) for r in rs)
        ran_out = sum(r.get("outcome") == "no_deal" and not walked(r) for r in rs)
        ab = Counter(r.get("abandon_reason") for r in rs if r.get("abandoned"))
        print(f"  {label:<10}{name:<13} n={n:3d}  signed a deal {len(deals) / n:5.1%} (below own fallback {below / n:5.1%})"
              f"  walked away {w / n:5.1%}  ran out {ran_out / n:5.1%}  abandoned {sum(ab.values()) / n:5.1%} {dict(ab) if ab else ''}")

print(f"== {env}: tool calls, tokens and reasoning")
for label, by in arms.items():
    rs = list(by.values())
    turns = Counter()
    withr = Counter()
    chars = Counter()
    for r in rs:
        for m in r.get("messages") or []:
            if m.get("role") != "assistant":
                continue
            names = [tc["function"]["name"] for tc in m.get("tool_calls") or []] or ["(no call)"]
            rc = m.get("reasoning_content") or ""
            for nme in set(names):
                turns[nme] += 1
                withr[nme] += bool(rc)
                chars[nme] += len(rc)
    tot, wr = sum(turns.values()), sum(withr.values())
    comp = st.fmean((r.get("usage") or {}).get("completion_tokens", 0) for r in rs)
    prompt = st.fmean((r.get("usage") or {}).get("prompt_tokens", 0) for r in rs)
    print(f"  {label:<10} calls/game {st.fmean(r.get('tool_calls_total', 0) for r in rs):.1f}  tool errors/game "
          f"{st.fmean(r.get('tool_errors', 0) for r in rs):.2f}  completion tokens/game {comp:.0f}  prompt tokens/game {prompt:.0f}"
          f"  turns with reasoning {wr}/{tot} ({wr / max(1, tot):.0%})")
    if wr:
        print("             reasoning by tool: " + "; ".join(
            f"{k} {withr[k]}/{turns[k]} ({chars[k] / max(1, withr[k]):.0f} chars)" for k in sorted(turns, key=lambda k: -turns[k])))
