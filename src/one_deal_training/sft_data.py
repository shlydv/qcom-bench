"""Teacher games -> fine-tuning data: the `filtered` set (best games per stratum) and the
`control` set (same number of games per stratum, picked at random).

Pure standard library apart from `one_deal.tools.TOOL_SPECS` (the tool schema list the styles
environment gives the model; the styles runner passes `one_deal.tools.TOOL_SPECS`)."""

from __future__ import annotations

import json
import math
import random
import statistics
from pathlib import Path
from typing import Iterable, Optional

CHARS_PER_TOKEN = 3.5
DROP_RULES = ("no_scored_record", "tool_errors", "text_only_turns", "abandoned", "no_score",
              "bad_tool_arguments", "heldout_style")
# Only applied (and only counted) when reasoning is kept; not part of DROP_RULES so existing stats are unchanged.
REASONING_DROP_RULE = "reasoning_has_special_tokens"
REASONING_FORBIDDEN = ("<|im_start|>", "<|im_end|>", "<think>", "</think>", "<tool_call>", "</tool_call>")


def tool_specs() -> list:
    from one_deal.tools import TOOL_SPECS
    specs = json.loads(json.dumps(TOOL_SPECS))  # plain copy
    assert specs, "TOOL_SPECS is empty"
    return specs


# ---------------------------------------------------------------- loading

def load_run(run_dir) -> list:
    """Latest non-error record per seed of one run folder (episodes.jsonl; a torn line is skipped).
    Returns (records, n_seeds_without_scored_record)."""
    path = Path(run_dir) / "episodes.jsonl"
    latest, seen = {}, set()
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            seen.add(r["seed"])
            if r.get("status") != "error":
                latest[r["seed"]] = r
    return [latest[k] for k in sorted(latest)], len(seen - set(latest))


# ---------------------------------------------------------------- conversion

def _content(v) -> str:
    return "" if v is None or v == "None" or not isinstance(v, str) else v


def _reasoning(m: dict) -> Optional[str]:
    """The teacher's reasoning of one assistant message (`reasoning`, else `reasoning_content`) without
    leading/trailing newlines, or None when absent or empty."""
    for key in ("reasoning", "reasoning_content"):
        v = m.get(key)
        if isinstance(v, str) and v.strip("\n"):
            return v.strip("\n")
    return None


def has_special_tokens(messages: list) -> bool:
    """True when any kept reasoning_content contains a chat-template control string."""
    return any(any(t in m["reasoning_content"] for t in REASONING_FORBIDDEN)
               for m in messages if m.get("role") == "assistant" and m.get("reasoning_content"))


def clean_messages(messages: list, keep_reasoning: bool = False) -> list:
    """OpenAI-style conversation, by default without the teacher's reasoning (with keep_reasoning each
    assistant message that has reasoning gets it as `reasoning_content`). Raises ValueError on tool-call
    arguments that are not valid JSON. Arguments are re-serialised with `json.dumps` (default
    separators), exactly what the Qwen client stores when it parses a model's tool call, so the
    history of a trained game looks the same as the history at inference."""
    out = []
    for m in messages:
        role = m.get("role")
        if role in ("system", "user"):
            out.append({"role": role, "content": _content(m.get("content"))})
        elif role == "tool":
            out.append({"role": "tool", "tool_call_id": m.get("tool_call_id"), "content": _content(m.get("content"))})
        elif role == "assistant":
            d = {"role": "assistant", "content": _content(m.get("content"))}
            rc = _reasoning(m) if keep_reasoning else None
            if rc is not None:
                d["reasoning_content"] = rc
            tcs = []
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                args = fn.get("arguments")
                if isinstance(args, str):
                    args = json.loads(args) if args.strip() else {}  # ValueError if invalid
                elif args is None:
                    args = {}
                tcs.append({"id": tc.get("id"), "type": "function",
                            "function": {"name": fn.get("name"), "arguments": json.dumps(args)}})
            if tcs:
                d["tool_calls"] = tcs
            out.append(d)
    return out


def est_tokens(game: dict, tools: list) -> float:
    n = len(json.dumps(tools))
    for m in game["messages"]:
        n += len(m.get("content") or "")
        for tc in m.get("tool_calls") or []:
            n += len(tc["function"]["name"]) + len(tc["function"]["arguments"])
    return n / CHARS_PER_TOKEN


# ---------------------------------------------------------------- selection

def collect(run_dirs: Iterable, heldout_style: Optional[str], keep_reasoning: bool = False):
    """Games passing every rule: list of dicts {id, teacher, seed, style, no_deal, score, messages}.
    Also returns the drop counts (each game counted once, by the first rule it fails, in the order
    of DROP_RULES) and the number of held-out-style games seen before any rule. With keep_reasoning
    the messages carry reasoning_content and a game whose reasoning holds a template control string
    is dropped and counted under `reasoning_has_special_tokens` (a key present only in that mode)."""
    drops = {k: 0 for k in DROP_RULES}
    if keep_reasoning:
        drops[REASONING_DROP_RULE] = 0
    games = []
    heldout_seen = 0
    for rd in run_dirs:
        teacher = Path(rd).name
        recs, n_no_scored = load_run(rd)
        drops["no_scored_record"] += n_no_scored
        for r in recs:
            hidden = (r.get("scenario") or {}).get("hidden") or {}
            style, no_deal = hidden.get("style"), bool(hidden.get("no_deal"))
            heldout_seen += style == heldout_style
            if (r.get("tool_errors") or 0) > 0:
                drops["tool_errors"] += 1
            elif (r.get("text_only_turns") or 0) > 0:
                drops["text_only_turns"] += 1
            elif r.get("abandoned"):
                drops["abandoned"] += 1
            elif r.get("score") is None:
                drops["no_score"] += 1
            else:
                try:
                    msgs = clean_messages(r["messages"], keep_reasoning=keep_reasoning)
                except (ValueError, KeyError, TypeError, AttributeError):
                    drops["bad_tool_arguments"] += 1
                    continue
                if heldout_style is not None and style == heldout_style:
                    drops["heldout_style"] += 1
                    continue
                if keep_reasoning and has_special_tokens(msgs):
                    drops[REASONING_DROP_RULE] += 1
                    continue
                games.append({"id": f"{teacher}:{r['seed']}", "teacher": teacher, "seed": r["seed"],
                              "style": style, "no_deal": no_deal, "score": float(r["score"]),
                              "messages": msgs})
    return games, drops, heldout_seen


def stratum_key(g: dict) -> tuple:
    return (g["teacher"], g["style"], g["no_deal"])


def n_keep(n: int, keep: float) -> int:
    return min(n, max(1, int(keep * n + 0.5))) if n else 0


def select(games: list, keep: float, rng) -> tuple:
    """(filtered, control): per stratum the top `keep` share by score (ties: lower seed first) and
    the same number of games drawn at random (rng seeds a separate generator per stratum, so the
    draw does not depend on the other strata)."""
    strata = {}
    for g in games:
        strata.setdefault(stratum_key(g), []).append(g)
    filtered, control = [], []
    for key in sorted(strata, key=lambda k: (k[0], str(k[1]), k[2])):
        gs = sorted(strata[key], key=lambda g: g["seed"])
        k = n_keep(len(gs), keep)
        filtered += sorted(gs, key=lambda g: (-g["score"], g["seed"]))[:k]
        pick = random.Random(f"{rng}:{key[0]}:{key[1]}:{key[2]}").sample(gs, k)
        control += sorted(pick, key=lambda g: g["seed"])
    order = lambda g: (g["teacher"], str(g["style"]), g["no_deal"], g["seed"])
    return sorted(filtered, key=order), sorted(control, key=order)


# ---------------------------------------------------------------- stats

def _mean(xs):
    return statistics.fmean(xs) if xs else None


def make_stats(games, filtered, control, drops, heldout_seen, tools, args: dict) -> dict:
    strata = {}
    for name, gs in (("all", games), ("filtered", filtered), ("control", control)):
        for g in gs:
            strata.setdefault(stratum_key(g), {"all": 0, "filtered": 0, "control": 0})[name] += 1
    styles = sorted({g["style"] for g in games}, key=str)
    mean_by_style = {name: {st: _mean([g["score"] for g in gs if g["style"] == st]) for st in styles}
                     for name, gs in (("all", games), ("filtered", filtered), ("control", control))}
    sets = {}
    for name, gs in (("all", games), ("filtered", filtered), ("control", control)):
        sets[name] = {"n": len(gs), "mean_score": _mean([g["score"] for g in gs]),
                      "est_tokens": round(sum(est_tokens(g, tools) for g in gs))}
    return {"args": args, "drops": drops, "heldout_style_games_seen": heldout_seen,
            "strata": [{"teacher": k[0], "style": k[1], "no_deal": k[2], **v}
                       for k, v in sorted(strata.items(), key=lambda kv: (kv[0][0], str(kv[0][1]), kv[0][2]))],
            "sets": sets, "mean_score_by_style": mean_by_style,
            "chars_per_token": CHARS_PER_TOKEN, "n_tools": len(tools)}


def format_table(stats: dict) -> str:
    L = []
    L.append(f"{'teacher':<28}{'style':<14}{'no_deal':<9}{'all':>6}{'filtered':>10}{'control':>9}")
    for s in stats["strata"]:
        L.append(f"{s['teacher']:<28}{str(s['style']):<14}{str(s['no_deal']):<9}{s['all']:>6}"
                 f"{s['filtered']:>10}{s['control']:>9}")
    st = stats["sets"]
    L.append(f"{'TOTAL':<51}{st['all']['n']:>6}{st['filtered']['n']:>10}{st['control']['n']:>9}")
    L.append("")
    L.append(f"{'mean score by style':<28}{'all':>8}{'filtered':>10}{'control':>9}")
    for style in stats["mean_score_by_style"]["all"]:
        row = [stats["mean_score_by_style"][n][style] for n in ("all", "filtered", "control")]
        L.append(f"{str(style):<28}" + "".join(f"{('n/a' if v is None else f'{v:.3f}'):>{w}}"
                                               for v, w in zip(row, (8, 10, 9))))
    row = [st[n]["mean_score"] for n in ("all", "filtered", "control")]
    L.append(f"{'overall':<28}" + "".join(f"{('n/a' if v is None else f'{v:.3f}'):>{w}}" for v, w in zip(row, (8, 10, 9))))
    L.append("")
    L.append("dropped by rule (each game counted once, first failing rule): "
             + ", ".join(f"{k} {v}" for k, v in stats["drops"].items())
             + f"   [held-out style games seen in total: {stats['heldout_style_games_seen']}]")
    L.append("rough tokens (chars/3.5, messages + tool schema per game): "
             + ", ".join(f"{n} {st[n]['est_tokens']:,}" for n in ("all", "filtered", "control")))
    return "\n".join(L)


# ---------------------------------------------------------------- driver

def build(run_dirs, out_dir, *, holdout_style: Optional[str] = "impatient", keep: float = 0.4, rng=0) -> dict:
    run_dirs = [str(r) for r in run_dirs]
    if not 0 < keep <= 1:
        raise ValueError("--keep must be in (0, 1]")
    tools = tool_specs()
    games, drops, heldout_seen = collect(run_dirs, holdout_style)
    filtered, control = select(games, keep, rng)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for name, gs in (("filtered", filtered), ("control", control)):
        with open(out / f"{name}.jsonl", "w") as f:
            for g in gs:
                f.write(json.dumps({"id": g["id"], "teacher": g["teacher"], "seed": g["seed"],
                                    "style": g["style"], "no_deal": g["no_deal"], "score": g["score"],
                                    "messages": g["messages"], "tools": tools}) + "\n")
    stats = make_stats(games, filtered, control, drops, heldout_seen, tools,
                       {"runs": run_dirs, "holdout_style": holdout_style, "keep": keep, "rng": rng})
    (out / "stats.json").write_text(json.dumps(stats, indent=2) + "\n")
    return stats
