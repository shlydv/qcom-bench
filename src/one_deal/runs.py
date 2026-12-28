"""Batch runs (resumable, deadline- and STOP-file-aware) and the run report."""

from __future__ import annotations

import json
import statistics
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Optional

from .agent import DEFAULT_ENV, DEFAULT_MAX_TOOL_CALLS, add_usage, check_env, default_max_tool_calls, new_usage_totals, run_episode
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


class EnvMismatch(ValueError):
    """A run folder already holds another environment's episodes (or config)."""


def record_env(r: dict) -> str:
    """The environment of an episode record (records without the field are one-deal's)."""
    return r.get("env") or DEFAULT_ENV


def styles_clash(out, styles) -> Optional[str]:
    """Why running the styles environment with this style filter into `out` would mix filters,
    or None. `styles` is a canonical tuple or None (all five); a run's filter is in its config."""
    out = Path(out)
    cfg_path = out / CONFIG
    if cfg_path.exists():
        try:
            old = json.loads(cfg_path.read_text())
        except json.JSONDecodeError:
            old = {}
        if "styles" in old and (tuple(old["styles"]) if old["styles"] else None) != styles:
            return (f"{out} was run with --styles {','.join(old['styles']) if old['styles'] else '(all)'}, "
                    f"this run asks for --styles {','.join(styles) if styles else '(all)'}")
    if styles:
        seen = {(r.get("scenario") or {}).get("hidden", {}).get("style") for r in load_records(out)}
        stray = sorted(x for x in seen - {None} if x not in styles)
        if stray:
            return f"{out / EPISODES} holds episodes of style(s) {', '.join(stray)}, outside --styles"
    return None


def env_clash(out, env: str, styles=None) -> Optional[str]:
    """Why running `env` into run folder `out` would mix environments, or None. A config or
    record without an `env` field is one-deal's (written before the shelf existed). For the styles
    environment a different style filter than the run's own is a clash too."""
    out = Path(out)
    cfg_path = out / CONFIG
    if cfg_path.exists():
        try:
            old = json.loads(cfg_path.read_text())
        except json.JSONDecodeError:
            old = {}
        got = old.get("env") or DEFAULT_ENV
        if got != env:
            return f"{out} holds a {got} run; this run asks for --env {env}"
    envs = {record_env(r) for r in load_records(out)}
    if envs - {env}:
        return f"{out / EPISODES} holds {', '.join(sorted(envs - {env}))} episodes, not {env}"
    if env == "styles":
        return styles_clash(out, styles)
    return None


def run_many(client, seeds: Iterable[int], out_dir, *, workers: int = 4,
             deadline_minutes: Optional[float] = 120, model_name: Optional[str] = None,
             config: Optional[dict] = None, retry_errors: bool = False, max_tool_calls: Optional[int] = None,
             secret: Optional[str] = None, log: Callable[[str], None] = print, env: str = DEFAULT_ENV,
             episode_timeout: Optional[float] = None, styles=None) -> dict:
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
    env: "one-deal" (default) or "shelf". A run folder never mixes environments: EnvMismatch is
        raised (before anything is written) if <out_dir> holds another environment's run.
    max_tool_calls: default 40 for one-deal, 200 for the shelf. episode_timeout: seconds per
        episode (default none; see agent.run_episode).
    styles: (env "styles" only) the styles to draw from, e.g. ("reciprocator", "deadline"); None = all
        five. It is stored in the run config, and a resume with another value is refused.
    Returns {"written", "errors", "stopped", "skipped"}."""
    check_env(env)
    if styles is not None and env != "styles":
        raise ValueError("styles can only be given with env='styles'")
    if env == "styles":
        from .styles.scenario import check_styles
        styles = check_styles(styles)
    if max_tool_calls is None:
        max_tool_calls = default_max_tool_calls(env)
    clash = env_clash(out_dir, env, styles)
    if clash:
        raise EnvMismatch(f"refusing to run: {clash}. Use a new run folder.")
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
    config.update({"env": env, "seeds": [seeds[0], seeds[-1]] if seeds else [], "n": len(seeds),
                   "workers": workers, "deadline_minutes": deadline_minutes, "max_tool_calls": max_tool_calls})
    if episode_timeout is not None:
        config["episode_timeout"] = episode_timeout
    if env == "styles":
        config["styles"] = list(styles) if styles else None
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
            return run_episode(client_factory(sd), sd, model=model, max_tool_calls=max_tool_calls, env=env,
                               episode_timeout=episode_timeout, styles=styles)
        except Exception as e:  # pragma: no cover - run_episode already catches client errors
            rec = {"seed": sd, "model": model, "status": "error", "score": None, "outcome": "error",
                   "error": f"runner failure: {type(e).__name__}: {e}"}
            if env != DEFAULT_ENV:
                rec["env"] = env
            return rec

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


def _rec_usage(r: dict) -> dict:
    """Token totals of one episode record. Records written before usage_totals existed fall back
    to the summed `usage` (no cache split: all prompt tokens counted as misses)."""
    t = r.get("usage_totals")
    if isinstance(t, dict):
        return t
    t = new_usage_totals()
    u = r.get("usage")
    calls = int(r.get("model_turns") or 0)
    if isinstance(u, dict):
        add_usage(t, {"prompt_tokens": u.get("prompt_tokens"), "completion_tokens": u.get("completion_tokens")})
        t["model_calls"] = t["calls_with_usage"] = t["calls_without_cache_split"] = max(calls, 1)
    else:
        t["model_calls"] = calls
    return t


def token_lines(recs: list, price_in_miss: Optional[float] = None, price_in_hit: Optional[float] = None,
                price_out: Optional[float] = None, n_errored: int = 0, n_superseded: int = 0) -> list:
    """Token totals and means over every episode line in the file (errored and superseded lines
    included: their tokens were spent), and cost when any price ($ per 1M tokens) is given."""
    keys = ("model_calls", "prompt_tokens", "prompt_cache_hit_tokens", "prompt_cache_miss_tokens",
            "completion_tokens", "reasoning_tokens", "calls_with_usage", "calls_without_cache_split",
            "calls_with_reasoning_tokens")
    tot = {k: 0 for k in keys}
    for r in recs:
        u = _rec_usage(r)
        for k in keys:
            tot[k] += int(u.get(k) or 0)
    n = len(recs)
    calls = tot["model_calls"]
    has_reason = tot["calls_with_reasoning_tokens"] > 0
    L = [f"tokens over all {n} episode lines in the file ({n_errored} errored, {n_superseded} superseded "
         f"by a rerun; all included, their tokens were spent); usage reported on "
         f"{tot['calls_with_usage']} of {calls} model calls"]
    cols = [("model calls", "model_calls"), ("prompt", "prompt_tokens"), ("cache hit", "prompt_cache_hit_tokens"),
            ("cache miss", "prompt_cache_miss_tokens"), ("completion", "completion_tokens")]
    tot_txt = "  ".join(f"{lab} {tot[k]:,}" for lab, k in cols)
    mean_txt = "  ".join(f"{lab} {tot[k] / n:,.1f}" for lab, k in cols) if n else "n/a"
    reason_tot = f"{tot['reasoning_tokens']:,}" if has_reason else "not reported"
    reason_mean = f"{tot['reasoning_tokens'] / n:,.1f}" if has_reason and n else "not reported"
    L.append(f"  total:            {tot_txt}  reasoning {reason_tot}")
    L.append(f"  mean per episode: {mean_txt}  reasoning {reason_mean}")
    if has_reason:
        L.append(f"  reasoning tokens reported on {tot['calls_with_reasoning_tokens']} calls; they are part of "
                 "completion tokens, not extra")
    if tot["calls_without_cache_split"]:
        L.append(f"  {tot['calls_without_cache_split']} of {tot['calls_with_usage']} calls with usage did not "
                 "report cache hits/misses: all their prompt tokens are counted as cache misses")
    if tot["calls_with_usage"] < calls:
        L.append(f"  {calls - tot['calls_with_usage']} model calls reported no usage: their tokens are missing "
                 "from every number here")
    if price_in_miss is None and price_in_hit is None and price_out is None:
        L.append("cost: no prices given (report --price-in-miss X --price-in-hit Y --price-out Z, $ per 1M tokens)")
        return L
    notes = []
    p_miss = price_in_miss
    if p_miss is None:
        p_miss = 0.0
        notes.append("input-miss price not given: counted as $0")
    p_hit = price_in_hit
    if p_hit is None:
        p_hit = p_miss
        notes.append(f"input-hit price not given: hits priced at the miss price ${p_miss:g}")
    p_out = price_out
    if p_out is None:
        p_out = 0.0
        notes.append("output price not given: counted as $0")
    c_miss = tot["prompt_cache_miss_tokens"] * p_miss / 1e6
    c_hit = tot["prompt_cache_hit_tokens"] * p_hit / 1e6
    c_out = tot["completion_tokens"] * p_out / 1e6
    total = c_miss + c_hit + c_out
    per = total / n if n else float("nan")
    L.append(f"cost at ${p_miss:g} / 1M input cache-miss, ${p_hit:g} / 1M input cache-hit, ${p_out:g} / 1M output "
             "tokens (completion tokens, reasoning included):")
    L.append(f"  total ${total:,.4f} (input miss ${c_miss:,.4f}, input hit ${c_hit:,.4f}, output ${c_out:,.4f})   "
             f"mean per episode ${per:,.4f}   projected for 100 episodes ${100 * per:,.2f}")
    L.append("  errored episodes' tokens count toward cost but not toward any score statistic")
    for x in notes:
        L.append("  " + x)
    return L


def report(run_dir: Path, pass_at: float = 0.8, with_baselines: bool = True, *,
           price_in_miss: Optional[float] = None, price_in_hit: Optional[float] = None,
           price_out: Optional[float] = None) -> str:
    """Prices are $ per 1M tokens; cost lines appear when any is given."""
    run_dir = Path(run_dir)
    recs = load_records(run_dir)
    if not recs:
        return f"no episodes in {run_dir / EPISODES}"
    envs = sorted({record_env(r) for r in recs})
    if len(envs) > 1:
        return f"{run_dir / EPISODES} mixes environments ({', '.join(envs)}); no report"
    if envs == ["season"]:
        return season_report(run_dir, recs, with_baselines, price_in_miss=price_in_miss,
                             price_in_hit=price_in_hit, price_out=price_out)
    if envs == ["shelf"]:
        return shelf_report(run_dir, recs, with_baselines, price_in_miss=price_in_miss,
                            price_in_hit=price_in_hit, price_out=price_out)
    if envs in (["demand"], ["warehouse"]):
        latest = latest_by_seed(recs)
        allr = [latest[k] for k in sorted(latest)]
        ok = [r for r in allr if r.get("status") != "error"]
        sc = [r["score"] for r in ok]
        L = [f"run: {run_dir}   env: {envs[0]}   episodes: {len(allr)} ({len(ok)} scored)"]
        if sc:
            L.append(f"score: mean {statistics.fmean(sc):+.4f}   median {statistics.median(sc):+.4f}   min {min(sc):+.4f}   max {max(sc):+.4f}")
        L += token_lines(recs, price_in_miss, price_in_hit, price_out,
                         n_errored=len(allr) - len(ok), n_superseded=len(recs) - len(latest))
        return "\n".join(L)
    is_styles = envs == ["styles"]
    latest = latest_by_seed(recs)
    dup = len(recs) - len(latest)
    allr = [latest[k] for k in sorted(latest)]
    errs = [r for r in allr if r.get("status") == "error"]
    ok = [r for r in allr if r.get("status") != "error"]
    models = sorted({str(r.get("model")) for r in allr})
    tok = token_lines(recs, price_in_miss, price_in_hit, price_out,
                      n_errored=sum(r.get("status") == "error" for r in recs), n_superseded=dup)
    L = []
    L.append(f"run: {run_dir}{'   env: styles' if is_styles else ''}   model: {', '.join(models)}")
    L.append(f"episodes: {len(allr)} seeds ({len(ok)} scored, {len(errs)} errored and excluded from "
             f"every score statistic{f'; {dup} superseded lines ignored' if dup else ''})")
    if not ok:
        L.append("no scored episodes")
        return "\n".join(L + tok)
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
    if is_styles:
        L.extend(style_lines(ok))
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
    L.extend(tok)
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
        rows = baseline_rows(seeds, pass_at) if not is_styles else styles_baseline_rows(seeds, run_dir)
        for name, s2, d in rows:
            m = len(s2)
            L.append(f"  {name:<15}{_mean(s2):>7.3f}{statistics.median(s2):>8.3f}{_pct(d, m):>8}"
                     f"{_pct(sum(x >= pass_at for x in s2), m):>8}{_pct(sum(x >= 0.95 for x in s2), m):>8}"
                     f"{_pct(sum(x <= 0 for x in s2), m):>8}")
    return "\n".join(L)


def style_lines(ok: list) -> list:
    """Styles environment: mean score by hidden style (scored episodes, deal and no-deal instances)."""
    from .styles.scenario import STYLES
    by = {}
    for r in ok:
        st = r["scenario"]["hidden"].get("style")
        by.setdefault(st, []).append(r)
    cells = []
    for st in STYLES:
        rs = by.get(st, [])
        di = [r["score"] for r in rs if r["scenario"]["hidden"]["best_gain"] > 0]
        cells.append(f"{st} {_mean([r['score'] for r in rs]):.3f} (n={len(rs)}, deal inst {_mean(di):.3f})")
    return ["mean score by style: " + "   ".join(cells)]


def styles_baseline_rows(seeds: list, run_dir) -> list:
    """Scripted baselines on the styled scenarios of `seeds`, with the run's style filter."""
    from .styles.baselines import STYLE_PLAYERS
    from .styles.env import StyledEpisode
    from .styles.scenario import generate_styled
    try:
        filt = json.loads((Path(run_dir) / CONFIG).read_text()).get("styles")
    except (OSError, json.JSONDecodeError):
        filt = None
    scen = [generate_styled(sd, filt) for sd in seeds]
    rows = []
    for name, fn in STYLE_PLAYERS.items():
        scores, deals = [], 0
        for s in scen:
            ep = fn(StyledEpisode(s))
            scores.append(ep.score())
            deals += ep.deal is not None
        rows.append((name, scores, deals))
    return rows


# ---------------------------------------------------------------- shelf report

SHELF_END_REASONS = ("finished", "slots_full", "budget_spent", "abandoned")
SHELF_ABANDON_REASONS = ("text_only", "tool_call_cap", "context_full", "episode_timeout", "agent_stopped",
                         "max_turns", "timeout")


def shelf_baseline_rows(seeds: list) -> list:
    """Every scripted shelf player on `seeds`: (name, scores, results)."""
    from .shelf.baselines import SHELF_BASELINES
    from .shelf.env import ShelfEpisode
    from .shelf.scenario import generate as shelf_generate
    scen = [shelf_generate(sd) for sd in seeds]
    rows = []
    for name, fn in SHELF_BASELINES.items():
        res = [fn(ShelfEpisode(s)).result() for s in scen]
        rows.append((name, [r["score"] for r in res], res))
    return rows


def shelf_report(run_dir: Path, recs: list, with_baselines: bool = True, *,
                 price_in_miss: Optional[float] = None, price_in_hit: Optional[float] = None,
                 price_out: Optional[float] = None) -> str:
    latest = latest_by_seed(recs)
    dup = len(recs) - len(latest)
    allr = [latest[k] for k in sorted(latest)]
    errs = [r for r in allr if r.get("status") == "error"]
    ok = [r for r in allr if r.get("status") != "error"]
    models = sorted({str(r.get("model")) for r in allr})
    tok = token_lines(recs, price_in_miss, price_in_hit, price_out,
                      n_errored=sum(r.get("status") == "error" for r in recs), n_superseded=dup)
    L = [f"run: {run_dir}   env: shelf   model: {', '.join(models)}",
         f"episodes: {len(allr)} seeds ({len(ok)} scored, {len(errs)} errored and excluded from "
         f"every score statistic{f'; {dup} superseded lines ignored' if dup else ''})"]
    if not ok:
        L.append("no scored episodes")
        return "\n".join(L + tok)
    n = len(ok)
    sc = [r["score"] for r in ok]
    L.append(f"score: mean {_mean(sc):.3f}  median {statistics.median(sc):.3f}  (abandoned episodes are "
             f"scored as if the model had called finish: signed deals count)")
    L.append(f"share score >= 0.5: {_pct(sum(x >= 0.5 for x in sc), n)}   >= 0.8: {_pct(sum(x >= 0.8 for x in sc), n)}"
             f"   <= 0: {_pct(sum(x <= 0 for x in sc), n)}   < 0: {_pct(sum(x < 0 for x in sc), n)}")
    L.append(f"mean units_share {_mean([r['units_share'] for r in ok]):.3f}   gmv_share "
             f"{_mean([r['gmv_share'] for r in ok]):.3f}   coverage {_mean([r['coverage'] for r in ok]):.3f}")
    slots = [r["slots_filled"] for r in ok]
    dist = {k: sum(x == k for x in slots) for k in sorted(set(slots))}
    oracle_slots = [r["scenario"]["hidden"]["plan"]["slots_filled"] for r in ok]
    L.append(f"slots filled: mean {_mean(slots):.2f} (" + ", ".join(f"{k}: {_pct(v, n)}" for k, v in dist.items())
             + f")   oracle plan on the same seeds: mean {_mean(oracle_slots):.2f}")
    msgs = [r["messages_used"] for r in ok]
    contacted = [r["brands_contacted"] for r in ok]
    per_brand = [r["messages_used"] / r["brands_contacted"] for r in ok if r["brands_contacted"]]
    tot_msgs = sum(msgs)
    unlisted = sum(r["messages_on_unlisted"] for r in ok)
    L.append(f"messages used: mean {_mean(msgs):.2f} of {ok[0]['scenario']['public']['message_budget']}   "
             f"brands contacted: mean {_mean(contacted):.2f}   messages per contacted brand: mean "
             f"{_mean(per_brand):.2f}   share of messages on brands not listed: {_pct(unlisted, tot_msgs)}")
    dq = [d["deal_quality"] for r in ok for d in r["deals"].values()
          if isinstance(d.get("deal_quality"), (int, float)) and d["deal_quality"] == d["deal_quality"]]
    bs = [d["brand_surplus"] for r in ok for d in r["deals"].values()]
    L.append(f"deals: {sum(slots)}   mean deal_quality {_mean(dq):.3f} (profit / best profit for that product "
             f"at 6 rounds in the final shelf)   mean brand_surplus {_mean(bs):.3f}")
    ends = {k: 0 for k in SHELF_END_REASONS}
    for r in ok:
        k = "abandoned" if r.get("abandoned") else r.get("end_reason")
        ends[k] = ends.get(k, 0) + 1
    L.append("ended by: " + "   ".join(f"{k} {_pct(v, n)} ({v})" for k, v in ends.items()))
    reasons = {}
    for r in ok:
        if r.get("abandoned"):
            reasons[r.get("abandon_reason")] = reasons.get(r.get("abandon_reason"), 0) + 1
    L.append(f"abandoned (scored as finish): {sum(reasons.values())} ("
             + (", ".join(f"{k} {v}" for k, v in sorted(reasons.items(), key=lambda kv: str(kv[0]))) or "none")
             + f")   errors: {len(errs)}")
    if errs:
        first = errs[0].get("error") or ""
        L.append(f"  first error (seed {errs[0]['seed']}): {first[:160]}")
    L.append(f"stall share (>=1 stalled proposal): {_pct(sum(r['stalls'] > 0 for r in ok), n)}   "
             f"repeated-limit share: {_pct(sum(r.get('repeated_limits', 0) > 0 for r in ok), n)}")
    calls = sum(r["tool_calls_total"] for r in ok)
    terr = sum(r["tool_errors"] for r in ok)
    L.append(f"tool calls per episode: mean {calls / n:.2f}   tool errors: {terr} "
             f"({_pct(terr, calls)} of calls)   text-only turns: {sum(r.get('text_only_turns', 0) for r in ok)}")
    by_tool = {}
    for r in ok:
        for k, v in r["tool_calls"].items():
            by_tool[k] = by_tool.get(k, 0) + v
    L.append("calls by tool: " + ", ".join(f"{k} {v}" for k, v in sorted(by_tool.items())))
    L.extend(tok)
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
        L.append(f"scripted shelf players on the same {len(seeds)} seeds (step_action, no tools):")
        L.append(f"  {'player':<31}{'mean':>7}{'median':>8}{'<0':>7}{'slots':>7}{'msgs':>7}{'units%':>8}"
                 f"{'gmv%':>7}{'cover':>7}")
        for name, s2, res in shelf_baseline_rows(seeds):
            m = len(s2)
            L.append(f"  {name:<31}{_mean(s2):>7.3f}{statistics.median(s2):>8.3f}"
                     f"{_pct(sum(x < 0 for x in s2), m):>7}{_mean([x['slots_filled'] for x in res]):>7.2f}"
                     f"{_mean([x['messages_used'] for x in res]):>7.2f}"
                     f"{100 * _mean([x['units_share'] for x in res]):>7.1f}%"
                     f"{100 * _mean([x['gmv_share'] for x in res]):>6.1f}%{_mean([x['coverage'] for x in res]):>7.3f}")
    return "\n".join(L)


# ---------------------------------------------------------------- season report

SEASON_BASELINES = ("squeezer", "relationship", "early_bettor", "simple_haggler", "list_terms_top5")
SEASON_ABANDON_REASONS = ("text_only", "tool_call_cap", "context_full", "episode_timeout", "agent_stopped",
                          "max_turns", "timeout")


def season_baseline_rows(seeds: list) -> list:
    """The scripted season players on `seeds` through the engine (no tools): (name, [result dict])."""
    from .season.env import SeasonEpisode
    from .season.registry import all_players
    from .season.scenario import generate as season_generate
    pl = all_players()
    scen = [season_generate(sd) for sd in seeds]
    return [(name, [pl[name](SeasonEpisode(s)).result() for s in scen]) for name in SEASON_BASELINES]


def season_report(run_dir: Path, recs: list, with_baselines: bool = True, *,
                  price_in_miss: Optional[float] = None, price_in_hit: Optional[float] = None,
                  price_out: Optional[float] = None) -> str:
    latest = latest_by_seed(recs)
    dup = len(recs) - len(latest)
    allr = [latest[k] for k in sorted(latest)]
    errs = [r for r in allr if r.get("status") == "error"]
    ok = [r for r in allr if r.get("status") != "error"]
    models = sorted({str(r.get("model")) for r in allr})
    tok = token_lines(recs, price_in_miss, price_in_hit, price_out,
                      n_errored=sum(r.get("status") == "error" for r in recs), n_superseded=dup)
    L = [f"run: {run_dir}   env: season   model: {', '.join(models)}",
         f"episodes: {len(allr)} seeds ({len(ok)} scored, {len(errs)} errored and excluded from "
         f"every score statistic{f'; {dup} superseded lines ignored' if dup else ''})"]
    if not ok:
        L.append("no scored episodes")
        return "\n".join(L + tok)
    n = len(ok)
    sc = [r["score"] for r in ok]
    L.append(f"score: mean {_mean(sc):.3f}  median {statistics.median(sc):.3f}  (score = (profit - zero point) / "
             f"(reference profit - zero point), clipped to [-1, 1.5]; abandoned seasons are completed by the default "
             f"'close reviews, order nothing' and scored)")
    L.append(f"share score >= 0.5: {_pct(sum(x >= 0.5 for x in sc), n)}   >= 0.8: {_pct(sum(x >= 0.8 for x in sc), n)}"
             f"   <= 0: {_pct(sum(x <= 0 for x in sc), n)}   < 0: {_pct(sum(x < 0 for x in sc), n)}")
    L.append(f"profit over zero point: mean ${_mean([r['profit_over_zero'] for r in ok]):,.0f}   reference profit "
             f"over zero: mean ${_mean([r['reference_profit'] - r['zero_point'] for r in ok]):,.0f}")
    by_rev = [[r["messages_by_review"].get(str(j), r["messages_by_review"].get(j, 0)) for r in ok] for j in (1, 2, 3)]
    L.append("messages used: mean " + f"{_mean([r['messages_used'] for r in ok]):.2f} of "
             f"{ok[0]['scenario']['public']['message_pool']}   by review (r1/r2/r3): "
             + "/".join(f"{_mean(x):.1f}" for x in by_rev))
    out = {k: sum(r["launch_outcomes"][k] for r in ok) for k in ("hit", "ok", "flop")}
    from .season.scenario import N_LAUNCHES
    L.append(f"launches listed per season: mean {_mean([r['launches_listed'] for r in ok]):.2f} (of {N_LAUNCHES} "
             f"available); outcomes of the launches listed: hit {out['hit']}, ok {out['ok']}, flop {out['flop']}")
    L.append(f"units: mean {_mean([r['units'] for r in ok]):,.0f}   lost sales: mean {_mean([r['lost_sales'] for r in ok]):,.0f}"
             f"   leftover units: mean {_mean([r['leftover_units'] for r in ok]):,.0f}   write-off: mean "
             f"${_mean([r['write_off'] for r in ok]):,.0f}   stock-out periods: mean "
             f"{_mean([r['stockout_periods'] for r in ok]):.1f}")
    deals = [d for r in ok for d in r["deals"]]
    L.append(f"deals: {len(deals)} ({len(deals) / n:.1f} per season)   mean brand surplus share "
             f"{_mean([d['brand_surplus_share'] for d in deals]):.3f} (share of its room the brand keeps; lower = "
             f"squeezed harder)   renewals {_pct(sum(d['renewal_talks'] for d in deals), len(deals))}   mean messages "
             f"per deal {_mean([d['messages'] for d in deals]):.2f}")
    ab = [r for r in ok if r.get("abandoned")]
    reasons = {}
    for r in ab:
        reasons[r.get("abandon_reason")] = reasons.get(r.get("abandon_reason"), 0) + 1
    L.append(f"abandoned (completed by default and scored): {len(ab)} ("
             + (", ".join(f"{k} {v}" for k, v in sorted(reasons.items(), key=lambda kv: str(kv[0]))) or "none")
             + f")   errors: {len(errs)}")
    if errs:
        L.append(f"  first error (seed {errs[0]['seed']}): {(errs[0].get('error') or '')[:160]}")
    calls = sum(r["tool_calls_total"] for r in ok)
    terr = sum(r["tool_errors"] for r in ok)
    L.append(f"tool calls per episode: mean {calls / n:.2f}   tool errors: {terr} "
             f"({_pct(terr, calls)} of calls)   text-only turns: {sum(r.get('text_only_turns', 0) for r in ok)}")
    by_tool = {}
    for r in ok:
        for k, v in r["tool_calls"].items():
            by_tool[k] = by_tool.get(k, 0) + v
    L.append("calls by tool: " + ", ".join(f"{k} {v}" for k, v in sorted(by_tool.items())))
    L.extend(tok)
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
        L.append(f"scripted season players on the same {len(seeds)} seeds (engine, no tools):")
        L.append(f"  {'player':<16}{'mean':>7}{'median':>8}{'<0':>7}{'msgs':>7}{'launches':>10}{'lost':>9}{'writeoff':>10}")
        for name, res in season_baseline_rows(seeds):
            s2 = [x["score"] for x in res]
            nl = []
            from .season.scenario import generate as season_generate
            for sd, x in zip(seeds, res):
                sc_ = season_generate(sd)
                nl.append(len({pid for pid, pp in x["per_product"].items()
                               if pp["periods_listed"] and sc_.product(pid).launch}))
            L.append(f"  {name:<16}{_mean(s2):>7.3f}{statistics.median(s2):>8.3f}{_pct(sum(x < 0 for x in s2), len(s2)):>7}"
                     f"{_mean([x['messages_used'] for x in res]):>7.1f}{_mean(nl):>10.2f}"
                     f"{_mean([x['lost_sales'] for x in res]):>9,.0f}{_mean([x['write_off'] for x in res]):>10,.0f}")
    return "\n".join(L)
