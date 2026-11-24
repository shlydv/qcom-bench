"""Stages of run 2 (embedded in the notebook payload; see kaggle/build_selfplay.py).

    setup -> locate s0 -> smoke -> generate -> build data -> train -> serve -> evaluate -> reports -> finalize

Run 1 trained Qwen3-1.7B on a teacher's games (top 40% by score vs random 40%) and the two came out
equal; about half of the score spread between games is the scenario, not the play. Here the student
trained in run 1 (its `control` adapter, called `s0`) plays every training scenario K times. One new
adapter is trained on the best of the K games per scenario (`best`), another on a random one of the K
(`random`): same scenarios, same number of games, only the choice within a scenario differs. Then `s0`,
`best` and `random` play the same evaluation seeds.

Reuses kaggle/train_eval.py (`te`): context and stage runner, servers, training, playing, reports.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
import traceback
from pathlib import Path
from typing import Optional

import train_eval as te
from one_deal_training import selfplay_data
from one_deal_training import summary as sm

log = te.log

# ---------------------------------------------------------------- settings

# run 1's `control` adapter, first folder that holds both files wins; then a recursive search
S0_INPUT_DIRS = [
    "/kaggle/input/notebooks/shlydv/one-deal-train-eval/train/control/final",
    "/kaggle/input/one-deal-train-eval/train/control/final",
]
S0_SEARCH_ROOT = "/kaggle/input"
S0_SUFFIX = "train/control/final"
S0_FILES = ("adapter_config.json", "adapter_model.safetensors")

K_REPS = 4                    # games per scenario
GEN_FIRST_SEED = 200000       # far from the evaluation seeds 0..299
GEN_N_SEEDS = 600
GEN_TEMPERATURE = 0.8         # every other sampling value as te.SAMPLING
GEN_WORKERS_PER_REP = 6       # per GPU
GEN_MAX_MIN = 100
GEN_EPISODE_TIMEOUT = 600
MIN_TRAIN_GAMES = 100
MAX_TRAIN_GAMES = 450
TRAIN_MAX_MIN = 150
EVAL_MIN_AFTER_TRAIN = 80
GEN_AFTER_RESERVE_MIN = 100   # time kept after generation for data, training start and the smoke-free rest

EVAL_ARMS = [{"arm": n, "model": n, "enable_thinking": True, "workers": 8, "workers_merged": 16}
             for n in ("s0", "best", "random")]
EVAL_PHASES = [
    {"env": "styles", "seeds": list(range(300)), "episode_timeout": 900, "need_min": 0},
    {"env": "one-deal", "seeds": list(range(100)), "episode_timeout": 900, "need_min": 20},
]
PAIRS = (("best", "random"), ("best", "s0"), ("random", "s0"))
SMOKE_TRAIN_FLAGS = ["--max-steps", "30", "--limit-games", "16", "--grad-accum", "2", "--epochs", "5",
                     "--log-every", "5", "--time-limit-min", "25"]


def make_ctx(**kw) -> te.Ctx:
    """A te.Ctx with run 2's arms, phases and limits (data folder: <work>/data)."""
    kw.setdefault("arms", EVAL_ARMS)
    kw.setdefault("phases", EVAL_PHASES)
    kw.setdefault("train_max_min", TRAIN_MAX_MIN)
    kw.setdefault("eval_min_after_train", EVAL_MIN_AFTER_TRAIN)
    kw.setdefault("data_dir", Path(kw["work"]) / "data")
    return te.Ctx(**kw)


def sp(ctx: te.Ctx) -> dict:
    """Run-2 facts kept on the context for the summary."""
    if not hasattr(ctx, "selfplay"):
        ctx.selfplay = {"s0": None, "generation": None, "data_stats": None}
    return ctx.selfplay


def rep_names(k: int = None) -> list:
    return [f"rep{i}" for i in range(K_REPS if k is None else k)]


# ---------------------------------------------------------------- locate s0

def _files_ok(d: Path) -> bool:
    return d.is_dir() and all((d / n).is_file() for n in S0_FILES)


def find_s0() -> tuple:
    """(folder or None, places searched)."""
    searched = []
    for d in S0_INPUT_DIRS:
        searched.append(str(d))
        if _files_ok(Path(d)):
            return Path(d), searched
    root = S0_SEARCH_ROOT
    searched.append(f"recursive search under {root} for a folder ending in {S0_SUFFIX}")
    if os.path.isdir(root):
        for cur, dirs, _files in os.walk(root):
            dirs.sort()
            here = cur.replace(os.sep, "/")
            if here.endswith("/" + S0_SUFFIX) and "/smoke/" not in here + "/" and _files_ok(Path(cur)):
                return Path(cur), searched
    return None, searched


def _list_input(root: str, depth: int = 2) -> str:
    lines = []
    if not os.path.isdir(root):
        return f"({root} does not exist)"
    for a in sorted(os.listdir(root)):
        lines.append(f"{root}/{a}")
        pa = os.path.join(root, a)
        if depth > 1 and os.path.isdir(pa):
            lines += [f"{root}/{a}/{b}" for b in sorted(os.listdir(pa))]
    return "\n".join(lines) or "(empty)"


def stage_locate_s0(ctx: te.Ctx):
    src, searched = find_s0()
    if src is None:
        log("s0 adapter not found. Searched:\n  " + "\n  ".join(searched))
        log(f"listing of {S0_SEARCH_ROOT}, two levels deep:\n{_list_input(S0_SEARCH_ROOT)}")
        ctx.halt("s0 adapter not found; searched " + "; ".join(searched))
        return
    sizes = {n: (src / n).stat().st_size for n in S0_FILES}
    log(f"s0 adapter: {src} {sizes}")
    if sizes["adapter_model.safetensors"] <= 1_000_000:
        ctx.halt(f"s0 adapter at {src} looks empty: adapter_model.safetensors has "
                 f"{sizes['adapter_model.safetensors']} bytes")
        return
    dst = ctx.work / "s0" / "final"  # writable and stable for vLLM; deleted again in finalize
    shutil.rmtree(dst, ignore_errors=True)
    shutil.copytree(src, dst)
    ctx.adapters = {"s0": dst}
    sp(ctx)["s0"] = {"source": str(src), "copy": str(dst), "sizes": sizes}
    log(f"copied to {dst}")


def s0_dir(ctx: te.Ctx) -> Path:
    d = ctx.adapters.get("s0")
    if d is None or not te.adapter_ok(Path(d)):
        raise RuntimeError("s0 adapter is not in place (stage_locate_s0 did not run or failed)")
    return Path(d)


# ---------------------------------------------------------------- generation

def serve_s0(ctx: te.Ctx, gpus: list, tag: str):
    """Servers with base + s0 (lora) or, if LoRA serving fails, s0 merged into the base weights."""
    s0 = s0_dir(ctx)
    if ctx.mode == "lora":
        if te.serve_lora(ctx, gpus, {"s0": s0}, tag=tag):
            return
        log("LoRA serving of s0 failed: merged weights")
        ctx.mode = "merged"
    if not te.merge_adapters(ctx, {"s0": s0}):
        raise RuntimeError("neither LoRA serving nor merging works for s0")
    if not te.start_merged(ctx, gpus, "s0", tag):
        raise RuntimeError("server for merged s0 did not start")


def play_reps(ctx: te.Ctx, reps: list, seeds: list, gpus: list, out_root: Path, *, deadline_min: float, label: str,
              episode_timeout: float = GEN_EPISODE_TIMEOUT):
    """Every rep plays all `seeds` (model s0, thinking on, GEN_TEMPERATURE), all reps at once. Seeds are dealt
    over the GPUs as in te.run_phase (shard j = seeds[j::n]); files: <out_root>/styles/<rep>/shard<j>/."""
    sampling = {**te.SAMPLING, "temperature": GEN_TEMPERATURE}
    shards = {g: list(seeds)[j::len(gpus)] for j, g in enumerate(gpus)}
    deadline_abs = time.time() + 60 * deadline_min
    log(f"[{label}] {len(reps)} reps x {len(seeds)} seeds on GPUs {gpus}, temperature {GEN_TEMPERATURE}, "
        f"{GEN_WORKERS_PER_REP} workers per rep and GPU, no new episode after {deadline_min:.0f} min")

    def go(rep, j, g):
        arm = {"arm": rep, "model": "s0", "enable_thinking": True}
        try:
            te._play(ctx, arm, g, j, "styles", shards[g], out_root, deadline_abs, episode_timeout, label,
                     workers=min(GEN_WORKERS_PER_REP, max(1, len(shards[g]))), sampling=sampling)
        except BaseException as e:
            ctx.errors.append(f"{label} {rep} gpu{g}: {type(e).__name__}: {e}")
            log(f"[{label}/{rep}/gpu{g}] FAILED: {type(e).__name__}: {e}")
            traceback.print_exc()
    ths = [threading.Thread(target=go, args=(rep, j, g)) for rep in reps for j, g in enumerate(gpus)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    for rep in reps:
        sm.merge_shards(out_root, "styles", rep)


def rep_stats(root: Path, reps: list, minutes: float) -> dict:
    out = {}
    for rep in reps:
        recs = sm.arm_records(root, "styles", rep)
        errs = sum(r.get("status") == "error" for r in recs)
        sc = [r["score"] for r in recs if r.get("status") != "error" and r.get("score") is not None]
        out[rep] = {"games_written": len(recs), "errors": errs, "mean_score": (sum(sc) / len(sc)) if sc else None,
                    "games_per_min": round(len(recs) / minutes, 2) if minutes > 0 else None}
    return out


def stage_generate(ctx: te.Ctx):
    gpus = ctx.gpus or [0]
    limit = min(GEN_MAX_MIN, ctx.minutes_left() - ctx.reserve_min - GEN_AFTER_RESERVE_MIN - ctx.eval_min_after_train)
    if limit < 15:
        raise RuntimeError(f"only {limit:.0f} min available for generation; not starting")
    seeds = selfplay_data.pick_seeds(GEN_FIRST_SEED, GEN_N_SEEDS, te.HELDOUT)
    log(f"generation: {len(seeds)} seeds {seeds[0]}..{seeds[-1]} (style {te.HELDOUT} skipped), {K_REPS} reps, "
        f"time limit {limit:.0f} min")
    t0 = time.time()
    serve_s0(ctx, gpus, "gen")
    root = ctx.work / "gen"
    try:
        play_reps(ctx, rep_names(), seeds, gpus, root, deadline_min=max(1.0, limit - (time.time() - t0) / 60),
                  label="gen")
    finally:
        te.stop_servers(ctx)
    minutes = (time.time() - t0) / 60
    stats = rep_stats(root, rep_names(), minutes)
    for rep, c in stats.items():
        ms = "n/a" if c["mean_score"] is None else f"{c['mean_score']:.3f}"
        log(f"[gen {rep}] games {c['games_written']}, errors {c['errors']}, mean score {ms}, "
            f"{c['games_per_min']} games/min")
    sp(ctx)["generation"] = {"first_seed": seeds[0], "last_seed": seeds[-1], "n_seeds": len(seeds), "k_reps": K_REPS,
                             "temperature": GEN_TEMPERATURE, "sampling": {**te.SAMPLING, "temperature": GEN_TEMPERATURE},
                             "workers_per_rep_per_gpu": GEN_WORKERS_PER_REP, "episode_timeout": GEN_EPISODE_TIMEOUT,
                             "time_limit_min": round(limit, 1), "minutes": round(minutes, 1), "serve_mode": ctx.mode,
                             "reps": stats}


# ---------------------------------------------------------------- data, training

def stage_build_data(ctx: te.Ctx):
    reps = [ctx.work / "gen" / "styles" / r for r in rep_names()]
    reps = [d for d in reps if (d / "episodes.jsonl").exists()]
    if not reps:
        # halt, not raise: without data the later stages would train nothing and evaluate s0 alone
        ctx.halt("no generated games: nothing to build the training data from")
        return
    stats = selfplay_data.build(reps, ctx.work / "data", heldout_style=te.HELDOUT, max_games=MAX_TRAIN_GAMES)
    log(selfplay_data.format_stats(stats))
    sp(ctx)["data_stats"] = stats
    ctx.data_dir = ctx.work / "data"
    few = {k: n for k, n in stats["n_games"].items() if n < MIN_TRAIN_GAMES}
    if few:
        ctx.halt(f"too few training games (need {MIN_TRAIN_GAMES} per set): {few}")


def stage_train(ctx: te.Ctx):
    limit = min(TRAIN_MAX_MIN, ctx.minutes_left() - ctx.reserve_min - ctx.eval_min_after_train)
    if len(ctx.gpus) < 2:
        limit /= 2  # the two adapters then train one after the other, as in run 1
    if limit < 20:
        raise RuntimeError(f"only {limit:.0f} min available for training; not starting")
    ctx.data_dir = ctx.work / "data"
    # merged copies of the smoke adapters (fallback mode) must not be reused; the one of s0 is the real s0
    ctx.merged = {k: v for k, v in ctx.merged.items() if k == "s0"}
    for n in ("best", "random"):
        shutil.rmtree(ctx.work / "merged" / n, ignore_errors=True)
    log(f"training best and random: wall clock limit {limit:.0f} min each; 3 epochs, effective batch 8 games")
    done = te.run_training(ctx, ctx.work / "train", ["--time-limit-min", f"{limit:.1f}"], names=("best", "random"))
    ctx.adapters = {n: d for n, d in {"s0": ctx.adapters.get("s0"), **done}.items() if d is not None and Path(d).exists()}
    for n, d in done.items():
        c = sm.loss_curve(Path(d).parent)
        log(f"[train {n}] first loss {c['first']}, last loss {c['last']}, steps {c['steps_done']}/{c['total_steps']}, "
            f"stopped: {c['stopped']}")


# ---------------------------------------------------------------- smoke

def _check_smoke_training(ctx: te.Ctx, done: dict):
    ctx.smoke["trained"] = sorted(done)
    if set(done) != {"best", "random"}:
        raise RuntimeError(f"smoke training finished for {sorted(done)} only")
    for n, d in done.items():
        c = sm.loss_curve(Path(d).parent)
        ctx.smoke[f"loss_{n}"] = {"first": c["first"], "last": c["last"], "skipped": c.get("skipped")}
        meta = json.loads((Path(d).parent / "train_meta.json").read_text())
        log(f"[smoke train {n}] losses {c['curve']}, skipped optimizer steps {meta['skipped_steps']}/"
            f"{meta['steps_done']}, peak GPU memory {meta['peak_gpu_mem_gb']:.1f} GB, {meta['minutes']:.1f} min")
        if not c["last"] or c["last"][1] != c["last"][1]:
            raise RuntimeError(f"smoke training {n}: no finite loss logged ({c['curve']})")
        if meta["skipped_steps"] > meta["steps_done"] // 2:
            raise RuntimeError(f"smoke training {n}: {meta['skipped_steps']} of {meta['steps_done']} steps skipped "
                               "by the fp16 loss scaler (overflow)")


def stage_smoke(ctx: te.Ctx):
    """s0 generates 2 reps x 4 seeds, a tiny data set is built, `best` and `random` train 30 steps, all three
    adapters are served and play 2 games each. On any failure: smoke_failure.txt and halt the later stages."""
    out_root = ctx.work / "smoke"
    why = None
    saved_adapters, saved_data = dict(ctx.adapters), ctx.data_dir
    try:
        s0 = s0_dir(ctx)
        gpus = ctx.gpus[:1] or [0]
        ctx.mode = "lora"
        serve_s0(ctx, gpus, "smoke_gen")  # falls back to merged weights, as run 1 does
        if ctx.mode == "lora":
            diff = te.adapters_change_output(ctx, {"s0": s0})
            ctx.smoke["adapter_changes_output"] = diff
            if not any(diff.values()):
                raise RuntimeError("s0 served but its output equals the base model's: the LoRA module is probably "
                                   "not applied")
        else:
            ctx.smoke["adapter_changes_output"] = "not checked (merged mode)"
        seeds = selfplay_data.pick_seeds(GEN_FIRST_SEED, 4, te.HELDOUT)
        play_reps(ctx, rep_names(2), seeds, gpus, out_root / "gen", deadline_min=30, label="smoke-gen")
        te.stop_servers(ctx)
        stats = selfplay_data.build([out_root / "gen" / "styles" / r for r in rep_names(2)], out_root / "data",
                                    heldout_style=te.HELDOUT, min_best=None, min_candidates=1)
        ctx.smoke["gen_games"] = {r: c["usable"] for r, c in stats["per_rep"].items()}
        ctx.smoke["data_games"] = stats["n_games"]
        log(f"smoke data:\n{selfplay_data.format_stats(stats)}")
        if min(stats["n_games"].values()) < 2:
            raise RuntimeError(f"smoke data has {stats['n_games']} games; need at least 2 per set")
        ctx.data_dir = out_root / "data"
        done = te.run_training(ctx, out_root / "train", list(SMOKE_TRAIN_FLAGS), names=("best", "random"))
        _check_smoke_training(ctx, done)
        ctx.data_dir = saved_data
        ctx.adapters_smoke = done
        if ctx.minutes_left() < ctx.reserve_min + 40:
            raise RuntimeError("not enough time left after the smoke training")
        adapters = {"s0": s0, **done}
        ctx.mode = "lora"
        if not te.serve_lora(ctx, gpus, adapters, tag="smoke"):
            log("LoRA serving failed: falling back to merged weights, served one model after another")
            ctx.mode = "merged"
            if not te.merge_adapters(ctx, adapters):
                raise RuntimeError("neither LoRA serving nor merging adapters works")
        ctx.smoke["serve_mode"] = ctx.mode
        ctx.adapters = dict(adapters)  # config of the smoke runs names the smoke adapters
        te.run_phase(ctx, "styles", [0, 1], gpus, adapters, out_root / "runs", deadline_min=40, episode_timeout=900,
                     label="smoke")
        te.stop_servers(ctx)
        problems = []
        for arm in te.available_arms(ctx, adapters):
            recs = sm.arm_records(out_root / "runs", "styles", arm["arm"])
            ok_recs = [r for r in recs if r.get("status") != "error"]
            calls = sum(r.get("tool_calls_total", 0) for r in ok_recs)
            log(f"\n##### smoke {arm['arm']}: {len(recs)} episodes, {len(ok_recs)} not errored, scores "
                f"{[r.get('score') for r in recs]}, tool calls {calls}")
            if recs:
                te.show_transcript(recs[0])
            ctx.smoke[arm["arm"]] = {"episodes": len(recs), "not_errored": len(ok_recs), "tool_calls": calls}
            if not recs or not ok_recs:
                problems.append(f"{arm['arm']}: no episode finished without error "
                                f"({recs[0].get('error') if recs else 'no episodes'})")
            elif calls == 0:
                problems.append(f"{arm['arm']}: no tool call in any episode")
        if problems:
            raise RuntimeError("; ".join(problems))
        log("SMOKE PASSED")
        ctx.smoke["passed"] = True
    except BaseException as e:
        why = f"{type(e).__name__}: {e}"
        ctx.smoke["passed"] = False
        ctx.smoke["failure"] = why
        traceback.print_exc()
    finally:
        ctx.adapters, ctx.data_dir = saved_adapters, saved_data
        try:
            te.stop_servers(ctx)
        except BaseException:
            pass
    ctx.work.mkdir(parents=True, exist_ok=True)
    (ctx.work / "smoke_result.json").write_text(json.dumps(ctx.smoke, indent=2, default=str) + "\n")
    if why:
        (ctx.work / "smoke_failure.txt").write_text(why + "\n")
        ctx.halt(f"smoke test failed: {why}")


# ---------------------------------------------------------------- serve, evaluate, reports

def stage_serve(ctx: te.Ctx):
    te.stage_serve(ctx)


def stage_eval(ctx: te.Ctx):
    te.stage_eval(ctx)  # te.SAMPLING (temperature 0.6), runs under <work>/runs/<env>/<arm>/


def stage_setup(ctx: te.Ctx):
    te.stage_setup(ctx)


def stage_reports(ctx: te.Ctx):
    te.stage_reports(ctx, pairs=PAIRS)


# ---------------------------------------------------------------- finalize

def zip_adapters(ctx: te.Ctx):
    """Only the final adapters (not the epoch checkpoints: run 1's 190 MB zips could not be downloaded)."""
    for n in ("best", "random"):
        d = ctx.work / "train" / n / "final"
        if d.exists():
            try:
                shutil.make_archive(str(ctx.work / f"adapter_{n}"), "zip", d)
            except BaseException as e:
                log(f"zip of {n} failed: {e}")


def cleanup_weights(ctx: te.Ctx):
    """Keep the output small: no epoch checkpoints, no smoke adapter weights, no copies of s0 or merged models."""
    targets = list((ctx.work / "train").glob("*/epoch-*")) + list((ctx.work / "smoke" / "train").glob("*/epoch-*"))
    targets += list((ctx.work / "smoke" / "train").glob("*/final"))
    targets += [ctx.work / "s0", ctx.work / "merged"]
    for t in targets:
        shutil.rmtree(t, ignore_errors=True)


def finalize(ctx: te.Ctx) -> dict:
    """Always run: stop servers and training, copy logs, zip the two adapters, write summary.json."""
    try:
        try:
            te.stop_servers(ctx)
            for p in ctx.train_procs.values():
                te.qc.stop(p, grace_s=5)
        except BaseException as ex:
            log(f"stop failed: {ex}")
        ctx.log_dir.mkdir(parents=True, exist_ok=True)
        for p in (ctx.work / "_vllm_logs").glob("*.log"):
            shutil.copy2(p, ctx.log_dir / p.name)
        for tag, root in (("train", ctx.work / "train"), ("smoke_train", ctx.work / "smoke" / "train")):
            for d in sorted(root.glob("*")) if root.exists() else []:
                for fn in ("train_log.txt", "stdout.log", "train_meta.json"):
                    if (d / fn).exists():
                        shutil.copy2(d / fn, ctx.log_dir / f"{tag}_{d.name}_{fn}")
        zip_adapters(ctx)
    except BaseException as ex:
        log(f"finalize copy step failed: {type(ex).__name__}: {ex}")
    finally:
        arms = [a["arm"] for a in ctx.arms]
        envs = [p["env"] for p in ctx.phases]
        train_dirs = {n: ctx.work / "train" / n for n in ("best", "random") if (ctx.work / "train" / n).exists()}
        s = sp(ctx)
        try:
            for env in envs:
                for arm in arms:
                    sm.merge_shards(ctx.runs_dir, env, arm)
            summary = sm.summarize(
                ctx.runs_dir, arms, envs, te.HELDOUT, train_dirs=train_dirs, versions=ctx.versions,
                timings={**ctx.timings, "total": round(ctx.minutes_used(), 2)}, errors=ctx.errors, pairs=PAIRS,
                extra={"commit": ctx.commit, "budget_min": ctx.budget_min, "n_gpus": ctx.n_gpus,
                       "serve_mode": ctx.mode, "halted": ctx.halted, "smoke": ctx.smoke, "phases": ctx.phase_log,
                       "sampling": te.SAMPLING, "base_model": te.BASE,
                       "adapters": {k: str(v) for k, v in ctx.adapters.items()},
                       "vllm_install_ok": ctx.vllm_ok, "torch_ok": ctx.torch_ok,
                       "s0": s["s0"], "generation": s["generation"], "data_stats": s["data_stats"],
                       "pairs": [list(p) for p in PAIRS]})
        except BaseException as ex:
            summary = {"commit": ctx.commit, "versions": ctx.versions, "stage_errors": ctx.errors,
                       "summarize_failed": f"{type(ex).__name__}: {ex}", "halted": ctx.halted, "smoke": ctx.smoke,
                       "s0": s["s0"], "generation": s["generation"], "data_stats": s["data_stats"],
                       "pairs": [list(p) for p in PAIRS]}
        path = ctx.work / "summary.json"
        ctx.work.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(summary, indent=2, default=str) + "\n")
        log(f"summary written to {path}")
        try:
            log(sm.format_summary(summary))
        except BaseException:
            pass
        try:
            cleanup_weights(ctx)
        except BaseException as ex:
            log(f"cleanup failed: {ex}")
        log(f"total minutes: {ctx.minutes_used():.1f}")
    return summary
