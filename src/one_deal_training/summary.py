"""Evaluation summary for the training proof: per arm and environment, from run folders.

Layout under the runs root (<work>/runs): <env>/<arm>/shard<j>/episodes.jsonl (one shard per GPU), merged by
`merge_shards` into <env>/<arm>/episodes.jsonl so `one_deal.runs.report` can read the arm.
Errored episodes (infrastructure failures) are excluded from every score; abandoned episodes
keep the score the runner gave them (0 in styles and one-deal). Standard errors are
std / sqrt(n); `paired` compares two arms on the seeds both scored.
"""

from __future__ import annotations

import json
import math
import shutil
import statistics
from pathlib import Path
from typing import Optional

from .lora_train import parse_log


def _load(path: Path) -> list:
    recs = []
    p = Path(path) / "episodes.jsonl"
    if not p.exists():
        return recs
    with open(p) as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    recs.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return recs


def arm_dir(runs_root, env: str, arm: str) -> Path:
    return Path(runs_root) / env / arm


def arm_records(runs_root, env: str, arm: str) -> list:
    """Latest record per seed over all shards of the arm (or the merged file when there are no shards)."""
    d = arm_dir(runs_root, env, arm)
    shards = sorted(d.glob("shard*"))
    recs = []
    for s in shards or [d]:
        recs += _load(s)
    latest = {}
    for r in recs:
        latest[r["seed"]] = r
    return [latest[k] for k in sorted(latest)]


def merge_shards(runs_root, env: str, arm: str) -> Optional[Path]:
    """Write <env>/<arm>/episodes.jsonl (+ config.json from the first shard) from the shards."""
    d = arm_dir(runs_root, env, arm)
    shards = sorted(d.glob("shard*"))
    if not shards:
        return d if (d / "episodes.jsonl").exists() else None
    recs = arm_records(runs_root, env, arm)
    with open(d / "episodes.jsonl", "w") as f:
        for r in recs:
            f.write(json.dumps(r) + "\n")
    for s in shards:
        if (s / "config.json").exists():
            shutil.copy2(s / "config.json", d / "config.json")
            break
    return d


def _mean(xs):
    return statistics.fmean(xs) if xs else None


def _se(xs):
    return statistics.stdev(xs) / math.sqrt(len(xs)) if len(xs) > 1 else None


def _cell(xs) -> dict:
    return {"n": len(xs), "mean": _mean(xs), "se": _se(xs)}


def no_deal_flag(r: dict):
    h = (r.get("scenario") or {}).get("hidden") or {}
    if "no_deal" in h:
        return bool(h["no_deal"])
    if "best_gain" in h:
        return h["best_gain"] <= 0
    return None


def score_stats(recs: list, heldout_style: Optional[str] = None) -> dict:
    ok = [r for r in recs if r.get("status") != "error" and r.get("score") is not None]
    sc = [r["score"] for r in ok]
    out = {"n_seeds": len(recs), "n_scored": len(ok), "errors": len(recs) - len(ok), **_cell(sc)}
    out["median"] = statistics.median(sc) if sc else None
    out["abandoned"] = sum(bool(r.get("abandoned")) for r in ok)
    by = {}
    for r in ok:
        if r.get("abandoned"):
            k = str(r.get("abandon_reason"))
            by[k] = by.get(k, 0) + 1
    out["abandoned_by_reason"] = by
    out["deal_rate"] = (sum(r.get("final_terms") is not None for r in ok) / len(ok)) if ok else None
    out["deal_instances"] = _cell([r["score"] for r in ok if no_deal_flag(r) is False])
    out["no_deal_instances"] = _cell([r["score"] for r in ok if no_deal_flag(r) is True])
    calls = sum(r.get("tool_calls_total", 0) for r in ok)
    terr = sum(r.get("tool_errors", 0) for r in ok)
    out["tool_calls"], out["tool_errors"] = calls, terr
    out["tool_error_rate"] = terr / calls if calls else None
    out["text_only_turns"] = sum(r.get("text_only_turns", 0) for r in ok)
    out["truncated_thinking_turns"] = sum(1 for r in recs for m in r.get("messages") or []
                                          if m.get("role") == "assistant" and m.get("truncated_thinking"))
    styles = {}
    for r in ok:
        st = ((r.get("scenario") or {}).get("hidden") or {}).get("style")
        if st is not None:
            styles.setdefault(st, []).append(r["score"])
    out["by_style"] = {st: _cell(v) for st, v in sorted(styles.items())}
    if heldout_style is not None:
        out["heldout_style"] = heldout_style
        out["heldout"] = out["by_style"].get(heldout_style, _cell([]))
        trained = [s for st, v in styles.items() if st != heldout_style for s in v]
        out["trained_styles"] = _cell(trained)
    return out


def paired(recs_a: list, recs_b: list) -> dict:
    """Mean of (score_a - score_b) over seeds scored in both."""
    a = {r["seed"]: r["score"] for r in recs_a if r.get("status") != "error" and r.get("score") is not None}
    b = {r["seed"]: r["score"] for r in recs_b if r.get("status") != "error" and r.get("score") is not None}
    diff = [a[s] - b[s] for s in sorted(set(a) & set(b))]
    return _cell(diff)


def loss_curve(train_dir) -> dict:
    """First and last logged loss of a training run (from train_log.txt) and the whole curve."""
    pts = parse_log(Path(train_dir) / "train_log.txt")
    meta = {}
    try:
        meta = json.loads((Path(train_dir) / "train_meta.json").read_text())
    except (OSError, json.JSONDecodeError):
        pass
    return {"first": pts[0] if pts else None, "last": pts[-1] if pts else None, "curve": pts,
            "steps_done": meta.get("steps_done"), "total_steps": meta.get("total_steps"),
            "n_games": meta.get("n_games"), "skipped": meta.get("skipped"), "stopped": meta.get("stopped"),
            "minutes": meta.get("minutes")}


PAIRS = (("filtered", "control"), ("filtered", "base-nothink"), ("filtered", "base-think"),
         ("control", "base-nothink"), ("control", "base-think"))


def summarize(runs_root, arms, envs, heldout_style: Optional[str], *, train_dirs: Optional[dict] = None,
              versions: Optional[dict] = None, timings: Optional[dict] = None, errors=None,
              extra: Optional[dict] = None, pairs=None) -> dict:
    pairs = PAIRS if pairs is None else pairs
    out = {"heldout_style": heldout_style, "arms": list(arms), "envs": list(envs), "results": {}, "paired": {},
           "training": {}, "versions": versions or {}, "timings_min": timings or {}, "stage_errors": list(errors or [])}
    for env in envs:
        recs = {arm: arm_records(runs_root, env, arm) for arm in arms}
        out["results"][env] = {arm: score_stats(r, heldout_style if env == "styles" else None)
                               for arm, r in recs.items() if r}
        out["paired"][env] = {f"{a}-{b}": paired(recs[a], recs[b]) for a, b in pairs
                              if a in recs and b in recs and recs[a] and recs[b]}
    for name, d in (train_dirs or {}).items():
        out["training"][name] = loss_curve(d)
    if extra:
        out.update(extra)
    return out


def format_summary(s: dict) -> str:
    """A short text table of the results (also printed in the notebook)."""
    f = lambda c: "n/a" if not c or c.get("mean") is None else (
        f"{c['mean']:.3f}" + (f"±{c['se']:.3f}" if c.get("se") is not None else "") + f"(n={c['n']})")
    L = []
    for env, arms in s["results"].items():
        L.append(f"== {env}")
        L.append(f"{'arm':<14}{'overall':<20}{'heldout':<20}{'deal inst':<20}{'no-deal inst':<20}{'err':>4}{'aband':>6}")
        for arm, st in arms.items():
            L.append(f"{arm:<14}{f(st):<20}{f(st.get('heldout')):<20}{f(st['deal_instances']):<20}"
                     f"{f(st['no_deal_instances']):<20}{st['errors']:>4}{st['abandoned']:>6}")
        for k, c in s["paired"].get(env, {}).items():
            L.append(f"  paired {k}: {f(c)}")
    return "\n".join(L)
