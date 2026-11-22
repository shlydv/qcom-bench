#!/usr/bin/env python3
"""Render one stored episode as a readable transcript (markdown).

Reads runs/<run>/episodes.jsonl (written by `one_deal.cli run` or by
scripts/run_claude_headless.py) and prints, in order: what the model was told, what it
thought, every tool call, every message to a brand and the brand's reply, and the result
next to the hidden numbers the model could not see. Read-only; no network.

    python scripts/show_transcript.py runs/styles-or-inkling-2-mini --seed 2
    python scripts/show_transcript.py runs/or-inkling-2-mini --seed 2 --thinking full --out t.md
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

MESSAGE_TOOLS = {"ask_brand", "propose_terms", "accept_offer", "walk_away", "finish"}


def money(x) -> str:
    return f"${x:,.0f}" if abs(x) >= 100 else f"${x:,.2f}"


def terms_str(t: dict) -> str:
    return (f"wholesale ${t['wholesale_price']:.2f}, fee ${t['listing_fee']:,.0f}, "
            f"share {100 * t['revenue_share']:.1f}%")


def load_episode(run: Path, seed: int) -> dict:
    """Last scored line for the seed (a rerun supersedes earlier lines)."""
    found = None
    with open(run / "episodes.jsonl") as f:
        for line in f:
            if not line.strip():
                continue
            e = json.loads(line)
            if e.get("seed") == seed and e.get("status") == "done":
                found = e
    if found is None:
        sys.exit(f"no scored episode for seed {seed} in {run}")
    return found


def steps_http(ep: dict) -> list[dict]:
    """[{thinking, text, calls: [{name, args, result}]}] from an OpenAI-style message list."""
    steps, by_id = [], {}
    for m in ep["messages"]:
        if m["role"] == "assistant":
            step = {"thinking": m.get("reasoning") or m.get("reasoning_content") or "",
                    "text": m.get("content") or "", "calls": []}
            for tc in m.get("tool_calls") or []:
                try:
                    args = json.loads(tc["function"]["arguments"] or "{}")
                except json.JSONDecodeError:
                    args = {"_raw": tc["function"]["arguments"]}
                call = {"name": tc["function"]["name"], "args": args, "result": None}
                by_id[tc["id"]] = call
                step["calls"].append(call)
            steps.append(step)
        elif m["role"] == "tool" and m.get("tool_call_id") in by_id:
            try:
                by_id[m["tool_call_id"]]["result"] = json.loads(m["content"])
            except (json.JSONDecodeError, TypeError):
                by_id[m["tool_call_id"]]["result"] = {"_raw": m["content"]}
    return steps


def steps_claude(ep: dict, run: Path) -> list[dict]:
    """Same shape for a headless-Claude episode: thinking summaries come from the stream
    file, tool calls and results from the server-side record (in call order)."""
    calls = [{"name": c["name"], "args": c.get("arguments") or {}, "result": c.get("result")}
             for c in ep.get("calls", [])]
    stream = run / "streams" / f"seed_{ep['seed']}.jsonl"
    steps, i = [], 0
    if stream.exists():
        with open(stream) as f:
            for line in f:
                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if d.get("type") != "assistant":
                    continue
                step = {"thinking": "", "text": "", "calls": []}
                for b in d["message"].get("content", []):
                    if b["type"] == "thinking":
                        step["thinking"] += b.get("thinking") or ""
                    elif b["type"] == "text":
                        step["text"] += b.get("text") or ""
                    elif b["type"] == "tool_use" and i < len(calls):
                        step["calls"].append(calls[i])
                        i += 1
                if step["thinking"] or step["text"] or step["calls"]:
                    steps.append(step)
    if i < len(calls):  # no stream, or it was short: fall back to the bare calls
        steps.append({"thinking": "", "text": "", "calls": calls[i:]})
    return steps


def one_deal_value(pub: dict, t: dict) -> float:
    q, p = pub["forecast_units"], pub["retail_price"]
    return (p - t["wholesale_price"]) * q + t["revenue_share"] * p * q + t["listing_fee"]


def clip(text: str, limit: int | None) -> str:
    text = text.strip()
    if limit is None or len(text) <= limit:
        return text
    return text[:limit].rstrip() + f" … [{len(text) - limit:,} more characters]"


def header_one_deal(ep: dict) -> list[str]:
    pub, hid = ep["scenario"]["public"], ep["scenario"]["hidden"]
    out = [f"**Product:** {pub['product']} ({pub['category']}), {pub['archetype']} brand",
           f"**Told to the model:** retail price ${pub['retail_price']:.2f}; house forecast "
           f"{pub['forecast_units']:,} units; fallback profit {money(pub['outside_option'])}; "
           f"brand's list terms: {terms_str(pub['list_terms'])} "
           f"(worth {money(one_deal_value(pub, pub['list_terms']))} to the retailer); "
           f"{pub['message_limit']} messages.",
           "", "**Hidden from the model:**"]
    if hid.get("style"):
        out.append(f"- brand style: **{hid['style']}**")
    out += [f"- brand's limits: wholesale not below ${hid['w_floor']:.2f}, fee not above "
            f"{money(hid['F_cap'])}, share not above {100 * hid['r_cap']:.1f}%",
            f"- brand's own volume forecast: {hid['Q_B']:,} units ({hid['forecast']})"]
    if hid.get("no_deal"):
        out.append("- **no deal can beat the fallback here**; the right move is to walk away")
    else:
        out.append(f"- best deal the brand would sign: gain of {money(hid['best_gain'])} "
                   f"over the fallback")
    return out


def header_shelf(ep: dict) -> list[str]:
    pub, hid = ep["scenario"]["public"], ep["scenario"]["hidden"]
    out = [f"**Category:** {pub['category']}; {pub['slots']} slots, {pub['message_budget']} "
           f"messages in total, at most {pub['messages_per_brand']} per brand. An empty slot "
           f"earns {money(pub['filler']['profit_per_slot'])} from the store brand.", "",
           "| id | product | segment | retail | units alone | profit at list terms |",
           "|---|---|---|---|---|---|"]
    for p in pub["products"]:
        out.append(f"| {p['id']} | {p['product']} | {p['segment']} | ${p['retail_price']:.2f} "
                   f"| {p['standalone_units']:,} | {money(p['list_profit'])} |")
    plan = hid.get("plan")
    out += ["", f"**Hidden from the model:** best possible profit {money(hid['best_profit'])} "
                f"against {money(hid['baseline_profit'])} with every slot on the store brand."]
    if plan:
        out.append(f"Best plan found with full information: `{json.dumps(plan)[:400]}`")
    return out


def free_call_line(c: dict) -> str:
    a, r = c["args"], c["result"] or {}
    if c["name"] == "profit_calculator" and "profit" in r:
        who = f"{a['product']}: " if "product" in a else ""
        gain = r.get("gain_vs_fallback")
        tail = f" (gain {gain:+,.0f})" if gain is not None else ""
        try:
            return f"calculator, {who}{terms_str(a)} → profit {money(r['profit'])}{tail}"
        except (KeyError, TypeError):
            pass
    res = json.dumps(r)
    return f"{c['name']}({json.dumps(a) if a else ''}) → {res[:300]}{' …' if len(res) > 300 else ''}"


def render(ep: dict, run: Path, think_limit: int | None) -> str:
    env = ep.get("env", "one-deal")
    shelf = env == "shelf"
    pub = ep["scenario"]["public"]
    out = [f"# Seed {ep['seed']}: {ep['model']}"
           f"{' (' + ep['effort'] + ')' if ep.get('effort') else ''}, {env}", ""]
    out += header_shelf(ep) if shelf else header_one_deal(ep)
    out += ["", "---", ""]
    steps = steps_claude(ep, run) if "calls" in ep else steps_http(ep)
    n = 0
    for s in steps:
        if s["thinking"] and think_limit != 0:
            out += ["> *Model's thinking:* " + clip(s["thinking"], think_limit).replace("\n", "\n> "), ""]
        if s["text"].strip():
            out += ["*Model says:* " + s["text"].strip(), ""]
        free = [c for c in s["calls"] if c["name"] not in MESSAGE_TOOLS]
        if free:
            out += [f"- {free_call_line(c)}" for c in free] + [""]
        for c in (c for c in s["calls"] if c["name"] in MESSAGE_TOOLS):
            a, r = c["args"], c["result"] or {}
            if "error" in r or r.get("result") == "error":
                out += [f"- (tool error, no message used) {c['name']} {json.dumps(a)} → {json.dumps(r)[:300]}", ""]
                continue
            if c["name"] == "finish":  # closes the shelf; uses no message
                out += ["**The model closes the shelf.**", ""]
                continue
            n += 1
            who = f" to {a['product']}" if "product" in a else ""
            if c["name"] == "propose_terms":
                said = f"proposes {terms_str(a)}"
                if not shelf:
                    v = one_deal_value(pub, a)
                    said += f"  *(worth {money(v)} to the retailer, gain {v - pub['outside_option']:+,.0f})*"
            elif c["name"] == "ask_brand":
                said = f"asks about {a.get('topic', '?')}"
            else:
                said = c["name"].replace("_", " ")
            out.append(f"**Message {n}{who}: the model {said}**")
            reply = (r.get("reply") or json.dumps(r)).split("\nSTANDING OFFER")[0].strip()
            out.append(f"**Brand:** {reply}")
            so = r.get("standing_offer")
            if so and not shelf and r.get("result") == "countered":
                v = one_deal_value(pub, so)
                out.append(f"*(the counter is worth {money(v)} to the retailer, "
                           f"gain {v - pub['outside_option']:+,.0f})*")
            out.append("")
    out += ["---", ""]
    if shelf:
        out.append(f"**Result:** {ep['slots_filled']} of {pub['slots']} slots filled, "
                   f"{ep['messages_used']} messages used, ended by `{ep['end_reason']}`. Profit "
                   f"{money(ep['profit'])}; all store brand {money(ep['baseline_profit'])}; best "
                   f"possible {money(ep['best_profit'])}. **Score {ep['score']:.2f}.**")
        for pid, d in ep.get("deals", {}).items():
            out.append(f"- {pid}: {terms_str(d['terms'])}; {d['units']:,} units; profit "
                       f"{money(d['profit'])}; deal quality {d['deal_quality']:.2f}")
        out.append(f"- messages per brand: {ep.get('brand_messages')}; on brands never listed: "
                   f"{ep.get('messages_on_unlisted')}")
    else:
        hid = ep["scenario"]["hidden"]
        if ep["outcome"] == "deal":
            out.append(f"**Result:** deal at {terms_str(ep['final_terms'])}. Gain over fallback "
                       f"{money(ep['gain'])}; best possible {money(hid['best_gain'])}. "
                       f"**Score {ep['score']:.2f}.** Messages used: {ep['messages_used']}.")
        else:
            best = "no deal could beat the fallback" if hid.get("no_deal") else \
                f"best possible gain was {money(hid['best_gain'])}"
            out.append(f"**Result:** {ep['outcome'].replace('_', ' ')}; {best}. "
                       f"**Score {ep['score']:.2f}.** Messages used: {ep['messages_used']}.")
    return "\n".join(out) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("run", type=Path, help="run folder holding episodes.jsonl")
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--thinking", default="700",
                    help="characters of thinking kept per turn, 0 to hide it, or 'full' (default 700)")
    ap.add_argument("--out", type=Path, help="write here instead of stdout")
    a = ap.parse_args()
    limit = None if a.thinking == "full" else int(a.thinking)
    text = render(load_episode(a.run, a.seed), a.run, limit)
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(text)
        print(f"wrote {a.out}")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
