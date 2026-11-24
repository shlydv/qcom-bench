"""Self-play games -> fine-tuning data for run 2: per scenario (seed) the student played K times;
`best` keeps the highest-scoring game of each seed, `random` one random usable game of the same seed.
Both sets cover exactly the same seeds, so the only difference is the choice within a scenario.

Reuses `sft_data` for loading, the drop rules, message cleaning and the output line format."""

from __future__ import annotations

import json
import random
import statistics
from pathlib import Path
from typing import Optional

from . import sft_data


def pick_seeds(first: int, n: int, heldout_style: str) -> list:
    """The first `n` seeds from `first` upward whose styles-environment scenario has a style other than
    `heldout_style`. The style is the one `StyledEpisode(seed)` (and so every played record) has."""
    from one_deal.styles.scenario import generate_styled
    out, seed = [], first
    while len(out) < n:
        if generate_styled(seed).style != heldout_style:
            out.append(seed)
        seed += 1
    return out


def _mean(xs):
    return statistics.fmean(xs) if xs else None


def _line(g: dict, tools: list) -> dict:
    return {"id": g["id"], "teacher": g["teacher"], "seed": g["seed"], "style": g["style"], "no_deal": g["no_deal"],
            "score": g["score"], "messages": g["messages"], "tools": tools}


def build(rep_dirs, out_dir, *, heldout_style: Optional[str] = "impatient", min_best: Optional[float] = 0.0,
          min_candidates: int = 2, max_games: int = 450, rng=0) -> dict:
    rep_dirs = [str(r) for r in rep_dirs]
    tools = sft_data.tool_specs()
    per_rep, drops, by_seed = {}, {k: 0 for k in sft_data.DROP_RULES}, {}
    for rd in rep_dirs:
        name = Path(rd).name
        recs, _ = sft_data.load_run(rd)
        games, d, _ = sft_data.collect([rd], heldout_style)
        per_rep[name] = {"records": len(recs), "usable": len(games)}
        for k, v in d.items():
            drops[k] += v
        for g in games:
            by_seed.setdefault(g["seed"], []).append(g)
    all_games = [g for gs in by_seed.values() for g in gs]

    dropped = {"too_few_candidates": 0, "best_score_too_low": 0, "over_max_games": 0}
    kept = []
    for seed in sorted(by_seed):
        cands = sorted(by_seed[seed], key=lambda g: g["teacher"])
        if len(cands) < min_candidates:
            dropped["too_few_candidates"] += 1
        elif min_best is not None and max(g["score"] for g in cands) <= min_best:
            dropped["best_score_too_low"] += 1
        else:
            best = min(cands, key=lambda g: (-g["score"], g["teacher"]))
            pick = random.Random(f"{rng}:{seed}").choice(cands)
            kept.append((seed, best, pick))
    if len(kept) > max_games:
        dropped["over_max_games"] = len(kept) - max_games
        kept = kept[:max_games]
    best_set = [b for _s, b, _p in kept]
    rand_set = [p for _s, _b, p in kept]

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for name, gs in (("best", best_set), ("random", rand_set)):
        with open(out / f"{name}.jsonl", "w") as f:
            for g in gs:
                f.write(json.dumps(_line(g, tools)) + "\n")

    by_style, by_no_deal = {}, {"no_deal": 0, "deal": 0}
    for g in best_set:  # both sets share the seeds, hence the style and no_deal of each seed
        by_style[str(g["style"])] = by_style.get(str(g["style"]), 0) + 1
        by_no_deal["no_deal" if g["no_deal"] else "deal"] += 1
    nd = [(b, p) for _s, b, p in kept if b["no_deal"]]
    stats = {
        "args": {"rep_dirs": rep_dirs, "heldout_style": heldout_style, "min_best": min_best,
                 "min_candidates": min_candidates, "max_games": max_games, "rng": rng},
        "per_rep": per_rep, "drops": drops,
        "seeds": {"seen": len(by_seed), "kept": len(kept), "dropped": dropped},
        "n_games": {"best": len(best_set), "random": len(rand_set)},
        "mean_score": {"best": _mean([g["score"] for g in best_set]), "random": _mean([g["score"] for g in rand_set]),
                       "all_usable": _mean([g["score"] for g in all_games])},
        "share_best_strictly_higher": (sum(b["score"] > p["score"] for _s, b, p in kept) / len(kept)) if kept else None,
        "by_style": dict(sorted(by_style.items())), "by_no_deal": by_no_deal,
        "no_deal_seeds": {"n": len(nd), "best_score_positive": sum(b["score"] > 0 for b, _p in nd),
                          "random_score_positive": sum(p["score"] > 0 for _b, p in nd)},
    }
    (out / "stats.json").write_text(json.dumps(stats, indent=2) + "\n")
    return stats


def format_stats(stats: dict) -> str:
    f = lambda v: "n/a" if v is None else f"{v:.3f}"
    s, ms, nd = stats["seeds"], stats["mean_score"], stats["no_deal_seeds"]
    L = [f"{'rep':<10}{'records':>9}{'usable':>8}"]
    for name, c in stats["per_rep"].items():
        L.append(f"{name:<10}{c['records']:>9}{c['usable']:>8}")
    L.append("dropped games by rule: " + ", ".join(f"{k} {v}" for k, v in stats["drops"].items()))
    L.append(f"seeds: seen {s['seen']}, kept {s['kept']}, dropped " + ", ".join(f"{k} {v}" for k, v in s["dropped"].items()))
    L.append(f"games per set: best {stats['n_games']['best']}, random {stats['n_games']['random']}")
    L.append(f"mean score: best {f(ms['best'])}, random {f(ms['random'])}, all usable {f(ms['all_usable'])}")
    L.append(f"share of kept seeds where best > random pick: {f(stats['share_best_strictly_higher'])}")
    L.append("kept seeds by style: " + ", ".join(f"{k} {v}" for k, v in stats["by_style"].items())
             + f"; deal {stats['by_no_deal']['deal']}, no_deal {stats['by_no_deal']['no_deal']}")
    L.append(f"no_deal seeds {nd['n']}: games with score > 0: best {nd['best_score_positive']}, "
             f"random {nd['random_score_positive']}")
    return "\n".join(L)
