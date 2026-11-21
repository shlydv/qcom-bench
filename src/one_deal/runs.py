"""Batch runs (resumable, deadline- and STOP-file-aware) and the run report."""

from __future__ import annotations

import json
import statistics
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Optional

from .agent import run_episode
from .baselines import BASELINES
from .env import Episode
from .scenario import generate

EPISODES = "episodes.jsonl"
CONFIG = "config.json"
STOP = "STOP"
ABANDON_REASONS = ("text_only", "tool_call_cap", "context_full")  # see agent.run_episode


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_records(out: Path) -> list:
    """All records in file order. A torn last line (killed mid-write) is skipped."""
    path = Path(out) / EPISODES
    recs = []
    if not path.exists():
        return recs
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                recs.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return recs


def latest_by_seed(recs: Iterable[dict]) -> dict:
    """seed -> last record for that seed (a rerun of an errored seed replaces it)."""
    out = {}
    for r in recs:
        out[r["seed"]] = r
    return out


def run_many(client, seeds: Iterable[int], out_dir, *, workers: int = 4,
             deadline_minutes: Optional[float] = 120, model_name: Optional[str] = None,
             config: Optional[dict] = None, retry_errors: bool = False, max_tool_calls: int = 40,
             secret: Optional[str] = None, log: Callable[[str], None] = print) -> dict:
    """Programmatic entry point (the CLI `run` command is a thin wrapper).

    client: any object with `complete(messages, tools) -> dict` (see agent.ChatClient), shared
        by all workers, so `complete` may be called from several threads at once. Or a callable
        seed -> client, for clients that hold per-episode state (ScriptedChatClient).
    seeds: the seeds to play. out_dir: run folder. One JSON line per finished episode is
        appended to <out_dir>/episodes.jsonl and flushed. Seeds already in the file are skipped
        (errored ones too, unless retry_errors), so a restarted run never double-counts.
    deadline_minutes / <out_dir>/STOP: no new episode starts after the deadline or once the STOP
        file exists; running episodes finish and are written.
    config: extra fields for <out_dir>/config.json (never put a key in it). secret: a string
        (the API key) scrubbed from everything written.
    Returns {"written", "errors", "stopped", "skipped"}."""
    if hasattr(client, "complete"):
        client_factory = lambda _sd: client
    elif callable(client):
        client_factory = client
    else:
        raise TypeError("client must have a complete(messages, tools) method or be a callable seed -> client")
    model = model_name
    seeds = list(seeds)
    config = dict(config or {})
    config.setdefault("model", model_name)
    config.update({"seeds": [seeds[0], seeds[-1]] if seeds else [], "n": len(seeds), "workers": workers,
                   "deadline_minutes": deadline_minutes, "max_tool_calls": max_tool_calls})
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    cfg_path = out / CONFIG
    cfg = dict(config)
    if cfg_path.exists():
        try:
            old = json.loads(cfg_path.read_text())
        except json.JSONDecodeError:
            old = {}
        cfg["first_started_at"] = old.get("first_started_at", old.get("started_at"))
        cfg["resumed"] = old.get("resumed", 0) + 1
    else:
        cfg["first_started_at"] = _now()
        cfg["resumed"] = 0
    cfg["started_at"] = _now()
    _write_text(cfg_path, json.dumps(cfg, indent=2), secret)

    have = latest_by_seed(load_records(out))
    skip = {sd for sd, r in have.items() if not (retry_errors and r.get("status") == "error")}
    todo = [sd for sd in seeds if sd not in skip]
    log(f"{len(seeds)} seeds requested, {len(seeds) - len(todo)} already in {out / EPISODES}, "
        f"{len(todo)} to run")
    deadline = time.monotonic() + 60 * deadline_minutes if deadline_minutes is not None else None
    stop_file = out / STOP

    def can_start():
        if deadline is not None and time.monotonic() >= deadline:
            return False
        return not stop_file.exists()

    def job(sd):
        try:
            return run_episode(client_factory(sd), sd, model=model, max_tool_calls=max_tool_calls)
        except Exception as e:  # pragma: no cover - run_episode already catches client errors
            return {"seed": sd, "model": model, "status": "error", "score": None, "outcome": "error",
                    "error": f"runner failure: {type(e).__name__}: {e}"}

    written = errors = 0
    stopped = None
    it = iter(todo)
    every = max(1, len(todo) // 10)
    with open(out / EPISODES, "a") as f, ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        inflight = set()
        exhausted = False
        while True:
            while not exhausted and len(inflight) < max(1, workers):
                if not can_start():
                    stopped = stopped or ("STOP file" if stop_file.exists() else "deadline")
                    break
                sd = next(it, None)
                if sd is None:
                    exhausted = True
                    break
                inflight.add(ex.submit(job, sd))
            if not inflight:
                break
            done, inflight = wait(inflight, return_when=FIRST_COMPLETED)
            for fut in done:
                rec = fut.result()
                f.write(_scrub(json.dumps(rec, default=repr), secret) + "\n")
                f.flush()
                written += 1
                errors += rec.get("status") == "error"
                if written % every == 0 or written == len(todo):
                    sc = rec.get("score")
                    log(f"  {written}/{len(todo)} written (last: seed {rec['seed']}, {rec.get('outcome')}, "
                        f"score {'n/a' if sc is None else f'{sc:.3f}'})")
            if stopped and not inflight:
                break
    if stopped:
        log(f"stopped starting new episodes ({stopped}); {len(todo) - written} seeds not run")
    log(f"done: {written} episodes written ({errors} errors) to {out / EPISODES}")
    return {"written": written, "errors": errors, "stopped": stopped, "skipped": len(seeds) - len(todo)}


def _scrub(text: str, secret: Optional[str]) -> str:
    if secret and len(secret) >= 4:
        text = text.replace(secret, "***")
    return text


def _write_text(path: Path, text: str, secret: Optional[str]):
    path.write_text(_scrub(text, secret) + "\n")


# ---------------------------------------------------------------- report

HIST_BINS = [("<0", lambda x: x < 0), ("0", lambda x: x == 0), ("0-0.2", lambda x: 0 < x < 0.2),
             ("0.2-0.4", lambda x: 0.2 <= x < 0.4), ("0.4-0.6", lambda x: 0.4 <= x < 0.6),
             ("0.6-0.8", lambda x: 0.6 <= x < 0.8), ("0.8-0.95", lambda x: 0.8 <= x < 0.95),
             (">=0.95", lambda x: x >= 0.95)]


def _mean(xs):
    return statistics.fmean(xs) if xs else float("nan")


def _pct(a, b):
    return f"{100 * a / b:.1f}%" if b else "n/a"


def baseline_rows(seeds: list, pass_at: float) -> list:
    scen = [generate(sd) for sd in seeds]
    rows = []
    for name, fn in BASELINES.items():
        scores, deals = [], 0
        for s in scen:
            ep = fn(Episode(s))
            scores.append(ep.score())
            deals += ep.deal is not None
        rows.append((name, scores, deals))
    return rows


def report(run_dir: Path, pass_at: float = 0.8, with_baselines: bool = True) -> str:
    run_dir = Path(run_dir)
    recs = load_records(run_dir)
    if not recs:
        return f"no episodes in {run_dir / EPISODES}"
    latest = latest_by_seed(recs)
    dup = len(recs) - len(latest)
    allr = [latest[k] for k in sorted(latest)]
    errs = [r for r in allr if r.get("status") == "error"]
    ok = [r for r in allr if r.get("status") != "error"]
    models = sorted({str(r.get("model")) for r in allr})
    L = []
    L.append(f"run: {run_dir}   model: {', '.join(models)}")
    L.append(f"episodes: {len(allr)} seeds ({len(ok)} scored, {len(errs)} errored and excluded from "
             f"every score statistic{f'; {dup} superseded lines ignored' if dup else ''})")
    if not ok:
        L.append("no scored episodes")
        return "\n".join(L)
    sc = [r["score"] for r in ok]
    n = len(sc)
    best = lambda r: r["scenario"]["hidden"]["best_gain"]
    deal_inst = [r["score"] for r in ok if best(r) > 0]
    nodeal_inst = [r["score"] for r in ok if best(r) <= 0]
    deals = [r for r in ok if r.get("final_terms") is not None]
    L.append(f"score: mean {_mean(sc):.3f}  median {statistics.median(sc):.3f}  "
             f"(abandoned episodes score 0 on every instance)")
    L.append(f"deal rate: {_pct(len(deals), n)}   early close (deal before message 6): "
             f"{_pct(sum(r['early_close'] for r in deals), len(deals))} of deals")
    L.append(f"share score >= {pass_at:g} (pass-at): {_pct(sum(x >= pass_at for x in sc), n)}   "
             f">= 0.95: {_pct(sum(x >= 0.95 for x in sc), n)}   <= 0: {_pct(sum(x <= 0 for x in sc), n)}")
    L.append(f"mean on deal instances: {_mean(deal_inst):.3f} (n={len(deal_inst)})   "
             f"on no-deal instances: {_mean(nodeal_inst):.3f} (n={len(nodeal_inst)})")
    fc = {}
    for r in ok:
        fc.setdefault(r["scenario"]["hidden"]["forecast"], []).append(r["score"])
    L.append("by brand forecast: " + "   ".join(
        f"{k} {_mean(fc.get(k, [])):.3f} (n={len(fc.get(k, []))})" for k in ("optimistic", "pessimistic", "near")))
    L.append(f"stall share (>=1 stalled proposal): {_pct(sum(r['stalls'] > 0 for r in ok), n)}   "
             f"repeated-limit share: {_pct(sum(r.get('repeated_limits', 0) > 0 for r in ok), n)}")
    calls = sum(r["tool_calls_total"] for r in ok)
    terr = sum(r["tool_errors"] for r in ok)
    L.append(f"tool calls per episode: mean {calls / n:.2f}   tool errors: {terr} "
             f"({_pct(terr, calls)} of calls)   text-only turns: {sum(r['text_only_turns'] for r in ok)}")
    by_tool = {}
    for r in ok:
        for k, v in r["tool_calls"].items():
            by_tool[k] = by_tool.get(k, 0) + v
    L.append("calls by tool: " + ", ".join(f"{k} {v}" for k, v in sorted(by_tool.items())))
    ab = [r for r in ok if r.get("abandoned")]
    reasons = {k: 0 for k in ABANDON_REASONS}  # always shown, also when 0
    for r in ab:
        reasons[r.get("abandon_reason")] = reasons.get(r.get("abandon_reason"), 0) + 1
    ab_nd = sum(1 for r in ab if best(r) <= 0)
    L.append(f"abandoned (score 0): {len(ab)} ({', '.join(f'{k} {v}' for k, v in reasons.items()) or 'none'}; "
             f"{ab_nd} on no-deal instances, where walk_away would have scored 1)   errors: {len(errs)}")
    if errs:
        first = errs[0].get("error") or ""
        L.append(f"  first error (seed {errs[0]['seed']}): {first[:160]}")
    us = [r["usage"] for r in ok if r.get("usage")]
    if us:
        L.append(f"tokens per episode: prompt {_mean([u['prompt_tokens'] for u in us]):,.0f}  "
                 f"completion {_mean([u['completion_tokens'] for u in us]):,.0f}  (n={len(us)})")
    lat = [x for r in ok for x in (r.get("latency_s") or {}).get("model_calls", [])]
    if lat:
        L.append(f"latency per model call: mean {_mean(lat):.3f}s  max {max(lat):.3f}s   "
                 f"API retries: {sum(r.get('api_retries', 0) for r in ok)}")
    L.append("histogram of scores:")
    for label, pred in HIST_BINS:
        c = sum(1 for x in sc if pred(x))
        L.append(f"  {label:>8} | {'#' * round(50 * c / n):<50} {c:5d} ({_pct(c, n)})")
    if with_baselines:
        seeds = [r["seed"] for r in ok]
        L.append(f"scripted baselines on the same {len(seeds)} seeds (step_action, no tools):")
        L.append(f"  {'baseline':<15}{'mean':>7}{'median':>8}{'deal%':>8}{'>=' + format(pass_at, 'g'):>8}"
                 f"{'>=0.95':>8}{'<=0':>8}")
        for name, s2, d in baseline_rows(seeds, pass_at):
            m = len(s2)
            L.append(f"  {name:<15}{_mean(s2):>7.3f}{statistics.median(s2):>8.3f}{_pct(d, m):>8}"
                     f"{_pct(sum(x >= pass_at for x in s2), m):>8}{_pct(sum(x >= 0.95 for x in s2), m):>8}"
                     f"{_pct(sum(x <= 0 for x in s2), m):>8}")
    return "\n".join(L)
