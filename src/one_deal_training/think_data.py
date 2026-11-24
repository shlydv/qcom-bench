"""Run-3 training sets (one change each away from run 1's `control` set, the data of adapter `s0`).

    python -m one_deal_training.think_data --runs runs/train-styles-inkling \\
        --control training/data/v1/control.jsonl --out training/data/v2

Writes, in --out:
  think.jsonl    the games of the control set (same order, same line format as `sft_data.build`), but with
                 the teacher's reasoning kept as `reasoning_content` on the assistant turns that decide
                 (propose_terms, accept_offer, walk_away), each cut to its last 1200 characters;
  nodeal.jsonl   the control set unchanged (no reasoning), followed by every other usable teacher game of a
                 no-deal scenario, sorted by (teacher, seed), no reasoning;
  stats.json     counts, mean scores, reasoning share and length, estimated token counts.

The control games are matched to the teacher records by their `id` (`<teacher folder>:<seed>`, unique
here). A control game with no teacher record, or whose reasoning holds a chat-template control string
(rule `reasoning_has_special_tokens`), is left out of think.jsonl and counted in stats.json.
Pure standard library (apart from `one_deal.tools` through sft_data).

Why the reasoning is trimmed. With every turn's full reasoning a game is 8,800 tokens on average and a
no-deal game 12,500 (real tokenisation; the chars/3.5 estimate in stats.json is about 25% low on this text,
which is full of numbers): 29 of the 67 no-deal games would not fit a 12,288-token training sequence, and at
inference the same games would run past the server's context. The conclusion a decision rests on ("still
below fallback, so walk away") sits at the end of the reasoning of the turn that decides: with the last 1200
characters 84% of the deciding turns of no-deal games still name the fallback (91% untrimmed), a game is
5,400 tokens on average, a no-deal game 6,300, and none is over 10,240.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Optional

from . import sft_data
from .sft_data import CHARS_PER_TOKEN

TOKEN_THRESHOLDS = (8192, 10240, 12288)
DECISION_TOOLS = ("propose_terms", "accept_offer", "walk_away")
REASONING_TAIL_CHARS = 1200
_SENTENCE_START = re.compile(r"(?:(?<=[.!?])\s+|\n+)")


def tail_at_sentence(text: str, cap: int) -> str:
    """The last `cap` characters of `text`, moved forward to the next sentence or line start so that the kept
    text does not open mid-sentence. If that would leave less than half of `cap`, the plain cut is kept."""
    if cap <= 0 or len(text) <= cap:
        return text
    t = text[-cap:]
    m = _SENTENCE_START.search(t)
    if m and len(t) - m.end() >= cap // 2:
        t = t[m.end():]
    return t.strip()


def trim_reasoning(messages: list, decision_tools=DECISION_TOOLS, tail_chars: int = REASONING_TAIL_CHARS) -> list:
    """A copy of `messages` where `reasoning_content` stays only on assistant turns that call one of
    `decision_tools` (None = every turn), cut to its last `tail_chars` characters (0 = uncut)."""
    out = []
    for m in messages:
        m = dict(m)
        rc = m.get("reasoning_content")
        if m.get("role") == "assistant" and rc:
            names = {tc["function"]["name"] for tc in m.get("tool_calls") or []}
            if decision_tools is not None and not (names & set(decision_tools)):
                del m["reasoning_content"]
            else:
                kept = tail_at_sentence(rc, tail_chars).strip("\n")
                if kept:
                    m["reasoning_content"] = kept
                else:
                    del m["reasoning_content"]
        out.append(m)
    return out


def trim_stats(full: list, trimmed: list, decision_tools) -> dict:
    """What the trimming did, over the deciding turns that had reasoning (full and trimmed games in the same order)."""
    turns = cut = 0
    chars_full = chars_kept = 0
    nd = {"turns": 0, "fallback_full": 0, "fallback_kept": 0}
    for gf, gt in zip(full, trimmed):
        for mf, mt in zip(gf["messages"], gt["messages"]):
            if mf.get("role") != "assistant" or not mf.get("reasoning_content"):
                continue
            chars_full += len(mf["reasoning_content"])
            kept = mt.get("reasoning_content") or ""
            chars_kept += len(kept)
            if not kept:
                continue
            turns += 1
            cut += len(kept) < len(mf["reasoning_content"])
            if gf["no_deal"]:
                nd["turns"] += 1
                nd["fallback_full"] += "fallback" in mf["reasoning_content"].lower()
                nd["fallback_kept"] += "fallback" in kept.lower()
    return {"decision_tools": list(decision_tools) if decision_tools is not None else None,
            "turns_kept": turns, "turns_cut": cut, "reasoning_chars_before": chars_full,
            "reasoning_chars_kept": chars_kept, "no_deal_games_kept_turns": nd}


def _line(g: dict, tools: list) -> str:
    return json.dumps({"id": g["id"], "teacher": g["teacher"], "seed": g["seed"], "style": g["style"],
                       "no_deal": g["no_deal"], "score": g["score"], "messages": g["messages"],
                       "tools": tools}) + "\n"


def read_control(path) -> list:
    """[(id, raw line)] of the control file, in order."""
    out = []
    with open(path) as f:
        for line in f:
            if line.strip():
                out.append((json.loads(line)["id"], line if line.endswith("\n") else line + "\n"))
    return out


def est_tokens_with_reasoning(game: dict, tools: list) -> float:
    n = len(json.dumps(tools))
    for m in game["messages"]:
        n += len(m.get("content") or "") + len(m.get("reasoning_content") or "")
        for tc in m.get("tool_calls") or []:
            n += len(tc["function"]["name"]) + len(tc["function"]["arguments"])
    return n / CHARS_PER_TOKEN


def _count(xs) -> dict:
    out = {}
    for x in xs:
        out[str(x)] = out.get(str(x), 0) + 1
    return dict(sorted(out.items()))


def set_stats(games: list) -> dict:
    return {"n": len(games), "mean_score": sft_data._mean([g["score"] for g in games]),
            "by_style": _count(g["style"] for g in games), "by_no_deal": _count(g["no_deal"] for g in games)}


def think_stats(games: list, tools: list) -> dict:
    asst = [m for g in games for m in g["messages"] if m.get("role") == "assistant"]
    with_r = [m for m in asst if m.get("reasoning_content")]
    chars = [sum(len(m.get("reasoning_content") or "") for m in g["messages"]) for g in games]
    toks = [est_tokens_with_reasoning(g, tools) for g in games]
    over = {}
    for t in TOKEN_THRESHOLDS:
        over[str(t)] = {"all": sum(x > t for x in toks),
                        **{f"no_deal_{nd}": sum(x > t for x, g in zip(toks, games) if g["no_deal"] == nd)
                           for nd in (True, False)}}
    return {"assistant_turns": len(asst), "assistant_turns_with_reasoning": len(with_r),
            "share_turns_with_reasoning": (len(with_r) / len(asst)) if asst else None,
            "mean_reasoning_chars_per_game": sft_data._mean(chars),
            "mean_est_tokens_per_game": sft_data._mean(toks), "max_est_tokens": max(toks) if toks else None,
            "games_over_est_tokens": over}


def format_stats(stats: dict) -> str:
    L = []
    c = stats["control_match"]
    L.append(f"control set: {c['n_control']} games; matched to a teacher record {c['matched']}; "
             f"no teacher record {c['no_teacher_record']}; dropped for special tokens in reasoning "
             f"{c['reasoning_has_special_tokens']}")
    L.append("teacher drops (reasoning kept; each game once, first failing rule): "
             + ", ".join(f"{k} {v}" for k, v in stats["drops_think_mode"].items()))
    for name in ("think", "nodeal"):
        s = stats["sets"][name]
        ms = "n/a" if s["mean_score"] is None else f"{s['mean_score']:.3f}"
        L.append(f"{name:<7} games {s['n']}, mean score {ms}, by style {s['by_style']}, by no_deal {s['by_no_deal']}")
    t = stats["sets"]["think"]["reasoning"]
    L.append(f"think reasoning: {t['assistant_turns_with_reasoning']}/{t['assistant_turns']} assistant turns "
             f"({100 * t['share_turns_with_reasoning']:.1f}%), mean {t['mean_reasoning_chars_per_game']:.0f} "
             f"reasoning chars/game, mean est. {t['mean_est_tokens_per_game']:.0f} tokens/game "
             f"(max {t['max_est_tokens']:.0f}; chars/{CHARS_PER_TOKEN})")
    for th, v in t["games_over_est_tokens"].items():
        L.append(f"  games estimated over {th} tokens: {v['all']} "
                 f"(no_deal {v['no_deal_True']}, deal {v['no_deal_False']})")
    r = stats.get("reasoning_trim")
    if r:
        nd = r["no_deal_games_kept_turns"]
        L.append(f"reasoning kept on turns calling {r['decision_tools'] or 'any tool'}, last {r['tail_chars'] or 'all'} "
                 f"chars: {r['turns_kept']} turns ({r['turns_cut']} cut), {r['reasoning_chars_kept']:,} of "
                 f"{r['reasoning_chars_before']:,} reasoning chars; in no-deal games {nd['turns']} kept turns, "
                 f"'fallback' named in {nd['fallback_kept']} of them ({nd['fallback_full']} before the cut)")
    return "\n".join(L)


def build(run_dirs, control_path, out_dir, *, heldout_style: Optional[str] = "impatient",
          decision_tools=DECISION_TOOLS, tail_chars: int = REASONING_TAIL_CHARS) -> dict:
    run_dirs = [str(r) for r in run_dirs]
    tools = sft_data.tool_specs()
    control = read_control(control_path)
    ids = [i for i, _ in control]
    if len(set(ids)) != len(ids):
        raise ValueError("control ids are not unique; match on (teacher, seed) instead")
    plain, drops_plain, _ = sft_data.collect(run_dirs, heldout_style)
    thinking, drops_think, _ = sft_data.collect(run_dirs, heldout_style, keep_reasoning=True)
    plain_ids = {g["id"] for g in plain}
    by_id = {g["id"]: g for g in thinking}
    no_record = [i for i in ids if i not in plain_ids]
    special = [i for i in ids if i in plain_ids and i not in by_id]
    think_full = [by_id[i] for i in ids if i in by_id]
    think = [{**g, "messages": trim_reasoning(g["messages"], decision_tools, tail_chars)} for g in think_full]
    control_ids = set(ids)
    extra = sorted((g for g in plain if g["no_deal"] and g["id"] not in control_ids),
                   key=lambda g: (g["teacher"], g["seed"]))
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "think.jsonl", "w") as f:
        for g in think:
            f.write(_line(g, tools))
    with open(out / "nodeal.jsonl", "w") as f:
        for _i, raw in control:
            f.write(raw)
        for g in extra:
            f.write(_line(g, tools))
    plain_by_id = {g["id"]: g for g in plain}
    nodeal_games = [plain_by_id[i] for i in ids if i in plain_by_id] + extra
    stats = {
        "args": {"runs": run_dirs, "control": str(control_path), "heldout_style": heldout_style,
                 "decision_tools": list(decision_tools) if decision_tools is not None else None,
                 "tail_chars": tail_chars},
        "reasoning_trim": {**trim_stats(think_full, think, decision_tools), "tail_chars": tail_chars},
        "control_match": {"n_control": len(ids), "matched": len(think), "no_teacher_record": len(no_record),
                          "no_teacher_record_ids": no_record, "reasoning_has_special_tokens": len(special),
                          "reasoning_has_special_tokens_ids": special},
        "drops_plain": drops_plain, "drops_think_mode": drops_think,
        "nodeal_extra_games": len(extra),
        "nodeal_note": "stats of the nodeal set cover the control games found in the teacher records plus the extras",
        "sets": {"think": {**set_stats(think), "reasoning": think_stats(think, tools)},
                 "nodeal": set_stats(nodeal_games)},
        "chars_per_token": CHARS_PER_TOKEN,
    }
    (out / "stats.json").write_text(json.dumps(stats, indent=2) + "\n")
    return stats


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--runs", nargs="+", required=True, help="teacher run folders (each holds episodes.jsonl)")
    ap.add_argument("--control", required=True, help="run 1's control.jsonl")
    ap.add_argument("--out", required=True)
    ap.add_argument("--heldout-style", default="impatient")
    ap.add_argument("--tail-chars", type=int, default=REASONING_TAIL_CHARS,
                    help="keep the last N characters of a kept turn's reasoning (0 = all of it)")
    ap.add_argument("--all-turns", action="store_true", help="keep reasoning on every turn, not only the deciding ones")
    a = ap.parse_args(argv)
    stats = build(a.runs, a.control, a.out, heldout_style=a.heldout_style or None,
                  decision_tools=None if a.all_turns else DECISION_TOOLS, tail_chars=a.tail_chars)
    print(format_stats(stats))
    return 0


if __name__ == "__main__":
    sys.exit(main())
