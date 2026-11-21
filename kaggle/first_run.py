"""Stages of the first Kaggle run (embedded in the notebook payload; see kaggle/build.py).

The notebook cells call these functions in order. Every stage goes through `Ctx.stage`, which
checks the time budget, prints a header, and catches and records any exception, so a failing
stage never stops the notebook and `finalize` always runs (stop servers, copy logs, write
summary.json).

Backends: one `vllm serve` per model and GPU (QwenCompletionsClient). If vLLM did not install,
or its server is not healthy in time, the model falls back to transformers (HFBatchClient) on
the same GPU, unless torch is broken, in which case that model is skipped.
"""

from __future__ import annotations

import json
import shutil
import statistics
import threading
import time
import traceback
from pathlib import Path
from typing import Callable, Optional

import qwen_client as qc
from one_deal.runs import latest_by_seed, load_records, report, run_many

MODELS = [
    # workers = episodes in flight in the full run. 4B: 8, its KV cache holds only about 35k tokens
    # on a T4 at 0.90 memory; 1.7B: 16.
    {"model": "Qwen/Qwen3-4B", "tag": "qwen3-4b", "gpu": 0, "port": 8000, "hf_max_batch": 4, "workers": 8},
    {"model": "Qwen/Qwen3-1.7B", "tag": "qwen3-1.7b", "gpu": 1, "port": 8001, "hf_max_batch": 8, "workers": 16},
]
SAMPLING = {"max_tokens": 4096, "temperature": 0.6, "top_p": 0.95, "top_k": 20, "enable_thinking": True,
            "keep_reasoning_turns": 1}  # only the newest assistant turn's thinking goes back in the prompt
MAX_MODEL_LEN = 16384
HEALTH_TIMEOUT_MIN = 20
SMOKE_SEEDS = (0, 1, 2)
FULL_SEEDS = range(100)
FULL_WORKERS = 16  # default when a MODELS entry has no "workers"
RESERVE_MIN = 12  # kept free at the end: running episodes finish, reports, cleanup


def log(*a):
    print(*a, flush=True)


class Ctx:
    def __init__(self, *, work, start: float, budget_min: float, commit: str, n_gpus: int,
                 vllm_ok: bool, torch_ok: bool, versions: dict, fixture: Optional[str] = None,
                 models=None, smoke_seeds=SMOKE_SEEDS, full_seeds=FULL_SEEDS, full_workers=FULL_WORKERS,
                 reserve_min: float = RESERVE_MIN, backend_factory: Optional[Callable] = None):
        self.work = Path(work)
        self.start = start
        self.budget_min = budget_min
        self.commit = commit
        self.n_gpus = n_gpus
        self.vllm_ok = vllm_ok
        self.torch_ok = torch_ok
        self.versions = dict(versions)
        self.fixture = fixture
        self.models = [dict(m) for m in (models or MODELS)]
        self.smoke_seeds = list(smoke_seeds)
        self.full_seeds = list(full_seeds)
        self.full_workers = full_workers
        self.reserve_min = reserve_min
        self.backend_factory = backend_factory or make_backend
        self.sequential = n_gpus < 2
        self.entries = {}   # tag -> entry (backend, client, proc, results)
        self.active = []    # tags being worked on in this pass
        self.done_tags = []
        self.errors = []
        self.log_dir = self.work / "logs"
        self.tmp_log_dir = self.work / "_vllm_logs"

    # -- time
    def minutes_used(self) -> float:
        return (time.time() - self.start) / 60

    def minutes_left(self) -> float:
        return self.budget_min - self.minutes_used()

    def stage(self, name: str, fn: Callable, need_min: float = 0.0):
        left = self.minutes_left()
        log(f"\n=== {name}  (t+{self.minutes_used():.1f} min, {left:.1f} min left) ===")
        if left < need_min:
            log(f"SKIPPED: needs {need_min:.0f} min, {left:.1f} left")
            return None
        try:
            return fn()
        except BaseException as e:  # KeyboardInterrupt included: finalize must still run
            self.errors.append(f"{name}: {type(e).__name__}: {e}")
            log(f"STAGE FAILED: {name}: {type(e).__name__}: {e}")
            traceback.print_exc()
            return None

    def spec(self, tag):
        return next(m for m in self.models if m["tag"] == tag)

    def ready(self):
        return [t for t in self.active if self.entries.get(t, {}).get("client") is not None]


# ---------------------------------------------------------------- backends

def _render_for(ctx, model):
    try:
        return qc.hf_render(model), "hf_tokenizer"
    except Exception as e:
        if not ctx.fixture:
            raise
        log(f"  hf_render({model}) failed ({type(e).__name__}: {e}); using the jinja template "
            f"fixture without token counting")
        return qc.jinja_render(ctx.fixture), "jinja_fixture"


def make_backend(ctx: Ctx, spec: dict) -> dict:
    """vLLM server on spec's GPU if possible, else transformers on the same GPU, else none."""
    model, tag = spec["model"], spec["tag"]
    gpu = spec["gpu"] if not ctx.sequential else 0
    entry = {"tag": tag, "model": model, "backend": None, "client": None, "proc": None,
             "log_path": None, "gpu": gpu, "notes": []}
    if ctx.vllm_ok:
        ctx.tmp_log_dir.mkdir(parents=True, exist_ok=True)
        lp = ctx.tmp_log_dir / f"vllm_{tag}.log"
        entry["log_path"] = str(lp)
        t0 = time.time()
        log(f"[{tag}] starting vllm serve on GPU {gpu}, port {spec['port']} (log {lp})")
        proc = qc.start_vllm(model, gpu, spec["port"], lp, max_model_len=MAX_MODEL_LEN)
        entry["proc"] = proc
        wait_s = max(60.0, min(HEALTH_TIMEOUT_MIN * 60, (ctx.minutes_left() - ctx.reserve_min) * 60))
        ok = qc.wait_healthy(spec["port"], wait_s, proc)
        log(f"[{tag}] vllm healthy={ok} after {(time.time() - t0) / 60:.1f} min")
        if ok:
            render, how = _render_for(ctx, model)
            entry["client"] = qc.QwenCompletionsClient(
                f"http://127.0.0.1:{spec['port']}/v1", model, render, context_len=MAX_MODEL_LEN, **SAMPLING)
            entry["backend"] = "vllm"
            entry["notes"].append(f"prompt renderer: {how}")
            return entry
        log(f"[{tag}] vllm server not healthy; last 80 log lines:\n{qc.tail(lp, 80)}")
        qc.stop(entry["proc"])
        entry["notes"].append("vllm server not healthy in time")
    else:
        entry["notes"].append("vllm not installed")
    if not ctx.torch_ok:
        log(f"[{tag}] NO BACKEND: torch is broken (import or CUDA failed after the vLLM install); "
            f"this model is skipped")
        entry["notes"].append("torch broken: model skipped")
        return entry
    log(f"[{tag}] falling back to transformers (HFBatchClient) on GPU {gpu}")
    t0 = time.time()
    entry["client"] = qc.HFBatchClient(model, gpu, max_batch=spec.get("hf_max_batch", 8), **SAMPLING)
    entry["backend"] = "transformers"
    log(f"[{tag}] transformers model loaded in {(time.time() - t0) / 60:.1f} min")
    return entry


def stage_backends(ctx: Ctx):
    """Two GPUs: both models at once (one thread each). One GPU: the next pending model only."""
    if ctx.n_gpus < 1:
        log("no GPU visible: nothing to run")
        ctx.active = []
        return
    pending = [m["tag"] for m in ctx.models if m["tag"] not in ctx.done_tags and m["tag"] not in ctx.entries]
    ctx.active = pending[:1] if ctx.sequential else pending
    if ctx.sequential:
        log(f"one GPU: models run one after the other; now {ctx.active}")
    threads, results = [], {}

    def go(tag):
        try:
            results[tag] = ctx.backend_factory(ctx, ctx.spec(tag))
        except BaseException as e:
            log(f"[{tag}] backend setup failed: {type(e).__name__}: {e}")
            traceback.print_exc()
            ctx.errors.append(f"backend {tag}: {type(e).__name__}: {e}")
            results[tag] = {"tag": tag, "model": ctx.spec(tag)["model"], "backend": None, "client": None,
                            "proc": None, "log_path": None, "notes": [f"setup failed: {e}"]}

    for tag in ctx.active:
        th = threading.Thread(target=go, args=(tag,))
        th.start()
        threads.append(th)
    for th in threads:
        th.join()
    for tag in ctx.active:
        ctx.entries[tag] = results[tag]
        e = results[tag]
        log(f"[{tag}] backend: {e['backend'] or 'NONE'}  notes: {'; '.join(e['notes']) or '-'}")


# ---------------------------------------------------------------- transcripts

def _short(s, n):
    s = (s or "").strip()
    return s if len(s) <= n else s[: n - 3] + "..."


def show_transcript(rec: dict, think_chars: int = 400, tool_chars: int = 600):
    log(f"--- transcript: seed {rec['seed']}  status {rec['status']}  outcome {rec['outcome']}  "
        f"score {rec.get('score')}  tool errors {rec.get('tool_errors')}")
    if rec.get("error"):
        log(f"ERROR: {rec['error']}")
    for m in rec.get("messages") or []:
        role = m.get("role")
        if role == "system":
            log(f"[system] ({len(m.get('content') or '')} chars of brief)")
        elif role == "user":
            log(f"[user] {m.get('content')}")
        elif role == "assistant":
            flags = []
            if m.get("truncated_thinking"):
                flags.append("TRUNCATED THINKING")
            if m.get("parse_problems"):
                flags.append("parse problems: " + "; ".join(m["parse_problems"]))
            if m.get("finish_reason"):
                flags.append(f"finish={m['finish_reason']}")
            log(f"[assistant] {' | '.join(flags)}")
            if m.get("reasoning_content"):
                log(f"   think ({len(m['reasoning_content'])} chars): {_short(m['reasoning_content'], think_chars)}")
            if m.get("content"):
                log(f"   text: {_short(m['content'], 800)}")
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                log(f"   call {tc.get('id')}: {fn.get('name')}({_short(str(fn.get('arguments')), 300)})")
        elif role == "tool":
            log(f"[tool {m.get('tool_call_id')}] {_short(m.get('content'), tool_chars)}")


def truncated_turns(recs) -> int:
    return sum(1 for r in recs for m in r.get("messages") or []
               if m.get("role") == "assistant" and m.get("truncated_thinking"))


# ---------------------------------------------------------------- smoke and full runs

def full_workers(ctx: Ctx, tag: str) -> int:
    return int(ctx.spec(tag).get("workers") or ctx.full_workers)


def run_config(ctx: Ctx, entry: dict, kind: str, workers: int) -> dict:
    client = entry["client"]
    settings = client.settings() if hasattr(client, "settings") else dict(SAMPLING)
    return {"model": entry["model"], "backend": entry["backend"], "kind": kind, "workers": workers,
            "sampling": settings,
            "enable_thinking": settings.get("enable_thinking"), "vllm_version": ctx.versions.get("vllm"),
            "torch_version": ctx.versions.get("torch"), "transformers_version": ctx.versions.get("transformers"),
            "torch_version_before_install": ctx.versions.get("torch_before"), "commit": ctx.commit,
            "max_model_len": MAX_MODEL_LEN if entry["backend"] == "vllm" else None,
            "backend_notes": entry["notes"]}


def stage_smoke(ctx: Ctx):
    """Both models at once (one thread each); transcripts are printed one model at a time."""
    tags = ctx.ready()
    lock = threading.Lock()
    threads = [threading.Thread(target=_smoke_one, args=(ctx, t, lock)) for t in tags]
    for th in threads:
        th.start()
    for th in threads:
        th.join()


def _smoke_one(ctx: Ctx, tag: str, lock: threading.Lock):
    try:
        e = ctx.entries[tag]
        out = ctx.work / "runs" / "smoke" / tag
        t0 = time.time()
        log(f"[{tag}] smoke: seeds {ctx.smoke_seeds}, 3 workers, backend {e['backend']}")
        run_many(e["client"], ctx.smoke_seeds, out, workers=3,
                 deadline_minutes=max(1.0, ctx.minutes_left() - ctx.reserve_min), model_name=e["model"],
                 config=run_config(ctx, e, "smoke", 3), log=lambda s: log(f"[{tag}] {s}"))
        recs = [r for _, r in sorted(latest_by_seed(load_records(out)).items())]
        e["smoke_minutes"] = (time.time() - t0) / 60
        with lock:
            log(f"\n##### smoke: {tag} ({e['backend']})")
            if recs:
                show_transcript(recs[0])
            calls = sum(r.get("tool_calls_total", 0) for r in recs)
            terr = sum(r.get("tool_errors", 0) for r in recs)
            log(f"[{tag}] smoke done in {e['smoke_minutes']:.1f} min: statuses "
                f"{[r['status'] for r in recs]}, scores {[r.get('score') for r in recs]}, tool errors {terr} "
                f"of {calls} calls, truncated-thinking turns {truncated_turns(recs)}")
            if recs and all(r["status"] == "error" for r in recs):
                log(f"[{tag}] every smoke episode errored: no full run for this model. First error: "
                    f"{recs[0].get('error')}")
                e["skip_full"] = True
    except BaseException as ex:
        ctx.errors.append(f"smoke {tag}: {type(ex).__name__}: {ex}")
        log(f"[{tag}] smoke failed: {type(ex).__name__}: {ex}")
        traceback.print_exc()


def _throughput(recs, seconds):
    toks = [r["usage"]["completion_tokens"] for r in recs if r.get("usage")]
    if not toks or seconds <= 0:
        return None
    return sum(toks) / seconds


def stage_full(ctx: Ctx):
    tags = [t for t in ctx.ready() if not ctx.entries[t].get("skip_full")]
    if not tags:
        log("no model ready for the full run")
        return
    remaining_passes = 1
    if ctx.sequential:
        remaining_passes = max(1, sum(1 for m in ctx.models if m["tag"] not in ctx.done_tags))
    deadline = (ctx.minutes_left() - ctx.reserve_min) / remaining_passes
    log(f"full run: {tags}, seeds {ctx.full_seeds[0]}..{ctx.full_seeds[-1]}, workers "
        f"{ {t: full_workers(ctx, t) for t in tags} }, "
        f"deadline {deadline:.1f} min (no new episode starts after it)")
    if deadline < 1:
        log("not enough time left for a full run")
        return

    def go(tag):
        e = ctx.entries[tag]
        out = ctx.work / "runs" / tag
        e["run_dir"] = str(out)
        t0 = time.time()
        try:
            w = full_workers(ctx, tag)
            e["full_workers"] = w
            e["run_result"] = run_many(e["client"], ctx.full_seeds, out, workers=w,
                                       deadline_minutes=deadline, model_name=e["model"],
                                       config=run_config(ctx, e, "full", w),
                                       log=lambda s, tag=tag: log(f"[{tag}] {s}"))
        except BaseException as ex:
            ctx.errors.append(f"full run {tag}: {type(ex).__name__}: {ex}")
            log(f"[{tag}] full run failed: {type(ex).__name__}: {ex}")
            traceback.print_exc()
        e["full_seconds"] = time.time() - t0

    threads = [threading.Thread(target=go, args=(t,)) for t in tags]
    for th in threads:
        th.start()
    for th in threads:
        th.join()


def stage_reports(ctx: Ctx):
    for tag in ctx.active:
        e = ctx.entries.get(tag) or {}
        if not e.get("run_dir"):
            continue
        recs = list(latest_by_seed(load_records(e["run_dir"])).values())
        tp = _throughput(recs, e.get("full_seconds", 0))
        e["throughput_tok_s"] = tp
        head = (f"model {e['model']}   backend {e['backend']}   commit {ctx.commit}   "
                f"full run {e.get('full_seconds', 0) / 60:.1f} min   generation throughput "
                f"{'n/a' if tp is None else f'{tp:.0f} completion tokens/s'}   "
                f"truncated-thinking turns {truncated_turns(recs)}")
        txt = head + "\n" + report(Path(e["run_dir"]))
        (Path(e["run_dir"]) / "report.txt").write_text(txt + "\n")
        log(f"\n##### report: {tag}\n{txt}")


def release_active(ctx: Ctx):
    """Free the GPU(s) of the current pass and mark its models done."""
    for tag in ctx.active:
        e = ctx.entries.get(tag) or {}
        _release(e)
        if tag not in ctx.done_tags:
            ctx.done_tags.append(tag)
    ctx.active = []


def _release(e: dict):
    c = e.get("client")
    if c is not None and hasattr(c, "close"):
        try:
            c.close()
        except Exception as ex:
            log(f"[{e.get('tag')}] close failed: {ex}")
    if e.get("proc") is not None:
        qc.stop(e["proc"])


def run_pass(ctx: Ctx):
    ctx.stage("4. start backends", lambda: stage_backends(ctx), need_min=ctx.reserve_min + 5)
    ctx.stage("5. smoke test", lambda: stage_smoke(ctx), need_min=ctx.reserve_min + 3)
    ctx.stage("6. full run", lambda: stage_full(ctx), need_min=ctx.reserve_min + 2)
    ctx.stage("7. reports", lambda: stage_reports(ctx))
    ctx.stage("release GPU", lambda: release_active(ctx))


def run_remaining_sequential(ctx: Ctx):
    """One GPU only: play the models still pending, one pass each."""
    while ctx.sequential and ctx.n_gpus >= 1 and any(m["tag"] not in ctx.done_tags for m in ctx.models):
        if ctx.minutes_left() < ctx.reserve_min + 5:
            log("not enough time for the next model")
            break
        run_pass(ctx)


# ---------------------------------------------------------------- summary and cleanup

def _count_reasons(recs) -> dict:
    out = {}
    for r in recs:
        if r.get("abandoned"):
            k = str(r.get("abandon_reason"))
            out[k] = out.get(k, 0) + 1
    return out


def summarize(ctx: Ctx) -> dict:
    out = {"commit": ctx.commit, "budget_min": ctx.budget_min, "n_gpus": ctx.n_gpus,
           "versions": ctx.versions, "vllm_install_ok": ctx.vllm_ok, "torch_ok": ctx.torch_ok,
           "sampling": SAMPLING, "stage_errors": ctx.errors, "models": {}}
    for m in ctx.models:
        tag = m["tag"]
        e = ctx.entries.get(tag) or {}
        d = {"model": m["model"], "backend": e.get("backend"), "backend_notes": e.get("notes", []),
             "run_dir": e.get("run_dir")}
        recs = list(latest_by_seed(load_records(e["run_dir"])).values()) if e.get("run_dir") else []
        ok = [r for r in recs if r.get("status") != "error"]
        sc = [r["score"] for r in ok]
        calls = sum(r.get("tool_calls_total", 0) for r in ok)
        terr = sum(r.get("tool_errors", 0) for r in ok)
        n = len(sc)
        d.update({
            "n_episodes": len(recs), "n_scored": n,
            "mean": statistics.fmean(sc) if sc else None,
            "median": statistics.median(sc) if sc else None,
            "deal_rate": (sum(r.get("final_terms") is not None for r in ok) / n) if n else None,
            "share_ge_0.8": (sum(x >= 0.8 for x in sc) / n) if n else None,
            "share_ge_0.95": (sum(x >= 0.95 for x in sc) / n) if n else None,
            "share_le_0": (sum(x <= 0 for x in sc) / n) if n else None,
            "abandoned": sum(bool(r.get("abandoned")) for r in ok),
            "abandoned_by_reason": _count_reasons(ok),
            "context_full": sum(r.get("abandon_reason") == "context_full" for r in ok),
            "workers": e.get("full_workers"),
            "errors": len(recs) - n,
            "tool_error_rate": (terr / calls) if calls else None,
            "tool_calls": calls, "tool_errors": terr,
            "truncated_thinking_turns": truncated_turns(recs),
            "full_run_minutes": (e["full_seconds"] / 60) if e.get("full_seconds") else None,
            "throughput_completion_tok_s": e.get("throughput_tok_s"),
        })
        out["models"][tag] = d
    return out


def finalize(ctx: Ctx):
    """Always run: stop servers, close clients, copy logs, write summary.json."""
    try:
        for e in ctx.entries.values():
            try:
                _release(e)
            except BaseException as ex:
                log(f"release failed: {ex}")
        ctx.log_dir.mkdir(parents=True, exist_ok=True)
        if ctx.tmp_log_dir.exists():
            for p in ctx.tmp_log_dir.glob("*.log"):
                shutil.copy2(p, ctx.log_dir / p.name)
            log(f"vLLM logs copied to {ctx.log_dir}")
    finally:
        summary = summarize(ctx)
        summary["total_minutes"] = ctx.minutes_used()
        path = ctx.work / "summary.json"
        path.write_text(json.dumps(summary, indent=2, default=str) + "\n")
        log(f"summary written to {path}")
        for tag, d in summary["models"].items():
            mean = "n/a" if d["mean"] is None else f"{d['mean']:.3f}"
            log(f"  {tag}: backend {d['backend']}, scored {d['n_scored']}, mean {mean}, "
                f"abandoned {d['abandoned']}, errors {d['errors']}")
        log(f"total minutes: {ctx.minutes_used():.1f}")
    return summary
