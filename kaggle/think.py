"""Stages of run 3 (embedded in the notebook payload; see kaggle/build_think.py).

    setup -> smoke -> train -> serve -> evaluate -> reports -> finalize

Run 1's student (Qwen3-1.7B + LoRA trained on 453 teacher games with the reasoning removed, adapter `s0`)
copies the teacher's moves but not its one key judgment: in scenarios where no deal can beat walking away
it signs a losing deal far more often than the teacher. Two fixes, each one change away from `s0`, both
trained from the base model with run 1's LoRA hyperparameters:

  think    the same 453 games, the teacher's reasoning kept as a <think> block on the turns that decide
           (propose_terms, accept_offer, walk_away), each cut to its last 1200 characters: see
           one_deal_training.think_data for why (the untrimmed no-deal games do not fit). Trained with
           --keep-reasoning at max length 10240 tokens (the longest game is about 9,850 tokens, so none is
           dropped; at 8192 two no-deal games are); served with the reasoning kept in the history,
           keep_reasoning_turns 99, so the inference prompt is an exact prefix of the training text;
  nodeal   exactly run 1's training (no reasoning, max length 8192), on the same games plus every other
           usable teacher game of a no-deal scenario.

`think` trains on GPU 0 and `nodeal` on GPU 1, in parallel. Both then play the same evaluation seeds.
Data: think.jsonl, nodeal.jsonl, stats.json (built by one_deal_training.think_data). They are too big to
embed in the notebook (Kaggle rejects a source much above 1 MB), so they come from the private Kaggle dataset
attached to the kernel; `locate_data` finds them under /kaggle/input and halts the run when they are missing. Reuses
kaggle/train_eval.py (`te`): context and stage runner, servers, playing, reports.
"""

from __future__ import annotations

import json
import shutil
import threading
import time
import traceback
from pathlib import Path
from typing import Optional

import train_eval as te
from one_deal_training import sft_text
from one_deal_training import summary as sm

log = te.log

# ---------------------------------------------------------------- settings

DATA_DIR_REL = "training/data/v2"
DATA_INPUT_ROOT = "/kaggle/input"   # the attached dataset is mounted somewhere under here
DATA_FILES = ("think.jsonl", "nodeal.jsonl", "stats.json")
ARMS = ("think", "nodeal")
KEEP_ALL = 10 ** 6                 # lora_train's --keep-reasoning passes this many turns down
THINK_MAX_LEN = 10240
FALLBACK_MAX_LEN = 8192            # think retried at this length when its smoke training fails (memory)
NODEAL_MAX_LEN = 8192              # run 1's setting
THINK_TRAIN_MAX_MIN = 200
NODEAL_TRAIN_MAX_MIN = 200           # 554 games: about 135 min at run 1's speed
EVAL_MIN_AFTER_TRAIN = 150         # training is cut short so that this much time is left for serve + eval
THINK_SAMPLING = {**te.SAMPLING, "keep_reasoning_turns": 99}
EVAL_ARMS = [
    {"arm": "think", "model": "think", "enable_thinking": True, "workers": 12, "workers_merged": 16,
     "sampling": THINK_SAMPLING},
    {"arm": "nodeal", "model": "nodeal", "enable_thinking": True, "workers": 8, "workers_merged": 16,
     "sampling": None},  # None = te.SAMPLING, as run 1's trained arms
]
EVAL_PHASES = [
    # 1500 s, not run 1's 900: a thinking game is slower, and a timeout scores 0
    {"env": "styles", "seeds": list(range(300)), "episode_timeout": 1500, "need_min": 0},
    {"env": "one-deal", "seeds": list(range(100)), "episode_timeout": 1500, "need_min": 20},
]
PAIRS = (("think", "nodeal"),)
# The 16 longest games go first in the smoke file; with accumulation 2 the first epoch is 8 steps, so the 10
# steps cover every one of them (including the worst-case length) before the step limit.
SMOKE_N_GAMES = 16
SMOKE_TRAIN_FLAGS = ["--max-steps", "10", "--limit-games", str(SMOKE_N_GAMES), "--grad-accum", "2", "--epochs", "5",
                     "--log-every", "2", "--time-limit-min", "40"]


def make_ctx(**kw) -> te.Ctx:
    """A te.Ctx with run 3's arms, phases and limits (data folder: <repo>/training/data/v2)."""
    kw.setdefault("arms", EVAL_ARMS)
    kw.setdefault("phases", EVAL_PHASES)
    kw.setdefault("train_max_min", THINK_TRAIN_MAX_MIN)
    kw.setdefault("eval_min_after_train", EVAL_MIN_AFTER_TRAIN)
    kw.setdefault("data_dir", Path(kw["repo"]) / DATA_DIR_REL)
    return te.Ctx(**kw)


def th(ctx: te.Ctx) -> dict:
    """Run-3 facts kept on the context for the summary."""
    if not hasattr(ctx, "think"):
        ctx.think = {"max_len": THINK_MAX_LEN, "max_len_decision": None, "data_stats": None, "train_limits_min": None}
    return ctx.think


def arm_sampling(arm: dict) -> dict:
    return arm["sampling"] if arm.get("sampling") is not None else te.SAMPLING


def sampling_per_arm() -> dict:
    return {a["arm"]: arm_sampling(a) for a in EVAL_ARMS}


# ---------------------------------------------------------------- training

def train_extra(arm: str, limit_min: float, max_len: int, smoke: bool = False) -> list:
    """lora_train flags of one arm. `think` renders the reasoning (--keep-reasoning); `nodeal` is run 1's recipe."""
    flags = list(SMOKE_TRAIN_FLAGS) if smoke else ["--time-limit-min", f"{limit_min:.1f}"]
    if arm == "think":
        flags += ["--keep-reasoning", "--max-len", str(max_len)]
    else:
        flags += ["--max-len", str(NODEAL_MAX_LEN)]
    return flags


def run_training(ctx: te.Ctx, out_root: Path, extras: dict, names=ARMS) -> dict:
    """Like te.run_training with different flags per arm: `think` on GPU 0 and `nodeal` on GPU 1 at once (one after
    the other with a single GPU). Returns {name: final adapter dir} for those that finished."""
    outs = {n: out_root / n for n in names}
    gpus = ctx.gpus or [0]
    if len(gpus) >= 2:
        procs = {n: te.launch_train(ctx, n, gpus[i % len(gpus)], outs[n], extras[n]) for i, n in enumerate(names)}
        te.wait_train(ctx, procs, outs)
        rcs = {n: p.returncode for n, p in procs.items()}
    else:
        rcs = {}
        for n in names:
            p = te.launch_train(ctx, n, gpus[0], outs[n], extras[n])
            te.wait_train(ctx, {n: p}, {n: outs[n]})
            rcs[n] = p.returncode
    done = {}
    for n in names:
        fin = outs[n] / "final"
        if rcs.get(n) == 0 and te.adapter_ok(fin):
            done[n] = fin
        else:
            ctx.errors.append(f"training {n} failed (exit {rcs.get(n)}); see {outs[n] / 'stdout.log'}")
            log(f"[train {n}] FAILED, last output:\n{te.qc.tail(outs[n] / 'stdout.log', 40)}")
    return done


def stage_train(ctx: te.Ctx):
    wait = ctx.minutes_left() - ctx.reserve_min - ctx.eval_min_after_train
    limits = {"think": min(THINK_TRAIN_MAX_MIN, wait), "nodeal": min(NODEAL_TRAIN_MAX_MIN, wait)}
    if len(ctx.gpus) < 2:
        limits = {k: v / 2 for k, v in limits.items()}  # the two adapters then train one after the other
    if limits["think"] < 20:
        raise RuntimeError(f"only {limits['think']:.0f} min available for training; not starting")
    t = th(ctx)
    t["train_limits_min"] = {k: round(v, 1) for k, v in limits.items()}
    ctx.merged = {}  # merged copies of the smoke adapters (fallback mode) must not be reused
    shutil.rmtree(ctx.work / "merged", ignore_errors=True)
    extras = {n: train_extra(n, limits[n], t["max_len"]) for n in ARMS}
    log(f"training think (max len {t['max_len']}, reasoning kept) and nodeal (max len {NODEAL_MAX_LEN}): wall clock "
        f"limits {t['train_limits_min']} min; 3 epochs, effective batch 8 games")
    done = run_training(ctx, ctx.work / "train", extras)
    ctx.adapters = dict(done)
    for n, d in done.items():
        c = sm.loss_curve(Path(d).parent)
        log(f"[train {n}] first loss {c['first']}, last loss {c['last']}, steps {c['steps_done']}/{c['total_steps']}, "
            f"games {c['n_games']}, skipped {c['skipped']}, stopped: {c['stopped']}")


def training_meta(ctx: te.Ctx) -> dict:
    out = {}
    for n in ARMS:
        p = ctx.work / "train" / n / "train_meta.json"
        try:
            out[n] = json.loads(p.read_text())
        except (OSError, json.JSONDecodeError):
            pass
    return out


# ---------------------------------------------------------------- smoke

def load_tokenizer():
    from transformers import AutoTokenizer
    return AutoTokenizer.from_pretrained(te.BASE)


def longest_first(games: list, tok, render, max_len: int, keep_reasoning_turns: int, n: int = SMOKE_N_GAMES) -> tuple:
    """(the n longest games that fit under max_len tokens, longest first; their token counts; how many games
    were too long). Lengths are the real tokenisation of the training text."""
    sized, too_long = [], 0
    for g in games:
        ex, why = sft_text.encode_game(g, tok, render, max_len, keep_reasoning_turns)
        if ex is None:
            too_long += why == "too_long"
        else:
            sized.append((ex["n_tokens"], g))
    sized.sort(key=lambda x: -x[0])
    return [g for _n, g in sized[:n]], [k for k, _g in sized[:n]], too_long


def write_smoke_data(ctx: te.Ctx, out_dir: Path, tok, render, think_max_len: int) -> dict:
    """<out_dir>/think.jsonl and nodeal.jsonl: the longest games that fit each arm's max length, longest first."""
    out_dir.mkdir(parents=True, exist_ok=True)
    info = {}
    for name, max_len, keep in (("think", think_max_len, KEEP_ALL), ("nodeal", NODEAL_MAX_LEN, 0)):
        games = sft_text.read_games(ctx.data_dir / f"{name}.jsonl")
        top, toks, too_long = longest_first(games, tok, render, max_len, keep)
        if len(top) < 2:
            raise RuntimeError(f"smoke data for {name}: only {len(top)} games fit {max_len} tokens")
        with open(out_dir / f"{name}.jsonl", "w") as f:
            for g in top:
                f.write(json.dumps(g) + "\n")
        info[name] = {"max_len": max_len, "n_games": len(top), "tokens": toks, "games_too_long": too_long}
        log(f"smoke data {name}: {len(top)} longest games under {max_len} tokens, lengths {toks[:5]}...{toks[-1]}; "
            f"{too_long} of {len(games)} games too long")
    return info


def _check_smoke_training(ctx: te.Ctx, done: dict):
    ctx.smoke["trained"] = sorted(done)
    if set(done) != set(ARMS):
        raise RuntimeError(f"smoke training failed for {sorted(set(ARMS) - set(done))} "
                           f"(finished: {sorted(done)})")
    for n, d in done.items():
        c = sm.loss_curve(Path(d).parent)
        ctx.smoke[f"loss_{n}"] = {"first": c["first"], "last": c["last"], "skipped": c.get("skipped")}
        meta = json.loads((Path(d).parent / "train_meta.json").read_text())
        ctx.smoke[f"peak_gpu_mem_gb_{n}"] = meta.get("peak_gpu_mem_gb")
        log(f"[smoke train {n}] losses {c['curve']}, skipped optimizer steps {meta['skipped_steps']}/"
            f"{meta['steps_done']}, peak GPU memory {meta['peak_gpu_mem_gb']:.1f} GB, {meta['minutes']:.1f} min, "
            f"max_len {meta['args'].get('max_len')}, keep_reasoning {meta.get('keep_reasoning')}")
        if not c["last"] or c["last"][1] != c["last"][1]:
            raise RuntimeError(f"smoke training {n}: no finite loss logged ({c['curve']})")
        if meta["skipped_steps"] > meta["steps_done"] // 2:
            raise RuntimeError(f"smoke training {n}: {meta['skipped_steps']} of {meta['steps_done']} steps skipped "
                               "by the fp16 loss scaler (overflow)")


def smoke_train(ctx: te.Ctx, out_root: Path, tok, render) -> dict:
    """Train both smoke adapters on the longest games. If `think` fails at THINK_MAX_LEN (memory), retry it once
    at FALLBACK_MAX_LEN and use that length for the real training too; a second failure raises."""
    t = th(ctx)
    info = write_smoke_data(ctx, out_root / "data", tok, render, t["max_len"])
    ctx.smoke["smoke_data"] = info
    saved_data = ctx.data_dir
    ctx.data_dir = out_root / "data"
    try:
        extras = {n: train_extra(n, 0, t["max_len"], smoke=True) for n in ARMS}
        done = run_training(ctx, out_root / "train", extras)
        if "think" not in done and t["max_len"] != FALLBACK_MAX_LEN:
            why = f"smoke training of think at max len {t['max_len']} failed (see its stdout.log)"
            log(f"{why}: retrying once at max len {FALLBACK_MAX_LEN}; the real training will use it too")
            failed = out_root / "train" / f"think_maxlen{t['max_len']}_failed"
            shutil.rmtree(failed, ignore_errors=True)
            if (out_root / "train" / "think").exists():
                (out_root / "train" / "think").rename(failed)  # keeps its stdout.log for the postmortem
            t["max_len_decision"] = {"max_len": FALLBACK_MAX_LEN, "reason": why, "first_try": t["max_len"]}
            t["max_len"] = FALLBACK_MAX_LEN
            info = write_smoke_data(ctx, out_root / "data", tok, render, t["max_len"])
            ctx.smoke["smoke_data"] = info
            ctx.smoke["max_len_decision"] = t["max_len_decision"]
            retry = run_training(ctx, out_root / "train", {"think": train_extra("think", 0, t["max_len"], smoke=True)},
                                 names=("think",))
            done.update(retry)
        elif t["max_len_decision"] is None:
            t["max_len_decision"] = {"max_len": t["max_len"], "reason": "smoke training at the planned length passed"}
            ctx.smoke["max_len_decision"] = t["max_len_decision"]
    finally:
        ctx.data_dir = saved_data
    _check_smoke_training(ctx, done)
    return done


def reasoning_share(recs: list) -> tuple:
    """(assistant turns with non-empty reasoning_content, assistant turns) over the records' messages."""
    turns = [m for r in recs for m in (r.get("messages") or []) if m.get("role") == "assistant"]
    return sum(bool(m.get("reasoning_content")) for m in turns), len(turns)


def stage_smoke(ctx: te.Ctx):
    """Both adapters train 10 steps on the longest games (memory check), are served and play a few styles games each;
    the think adapter's games must contain reasoning_content (the format round-trips through server and client).
    On any failure: smoke_failure.txt and halt the later stages."""
    out_root = ctx.work / "smoke"
    why = None
    saved_adapters, saved_data = dict(ctx.adapters), ctx.data_dir
    try:
        tok = load_tokenizer()
        render = sft_text.hf_renderer(tok)
        done = smoke_train(ctx, out_root, tok, render)
        ctx.adapters_smoke = done
        gpus = ctx.gpus[:1] or [0]
        if ctx.minutes_left() < ctx.reserve_min + 40:
            raise RuntimeError("not enough time left after the smoke training")
        ctx.mode = "lora"
        if te.serve_lora(ctx, gpus, done, tag="smoke"):
            diff = te.adapters_change_output(ctx, done)
            ctx.smoke["adapter_changes_output"] = diff
            if not any(diff.values()):
                raise RuntimeError("adapters served but the output equals the base model's: the LoRA modules are "
                                   "probably not applied")
        else:
            log("LoRA serving failed: falling back to merged weights, served one model after another")
            ctx.mode = "merged"
            if not te.merge_adapters(ctx, done):
                raise RuntimeError("neither LoRA serving nor merging adapters works")
        ctx.smoke["serve_mode"] = ctx.mode
        ctx.adapters = dict(done)  # config of the smoke runs names the smoke adapters
        run_phase(ctx, "styles", ctx.smoke_seeds, gpus, done, out_root / "runs", deadline_min=40,
                  episode_timeout=900, label="smoke")
        te.stop_servers(ctx)
        problems = []
        for arm in te.available_arms(ctx, done):
            recs = sm.arm_records(out_root / "runs", "styles", arm["arm"])
            ok_recs = [r for r in recs if r.get("status") != "error"]
            calls = sum(r.get("tool_calls_total", 0) for r in ok_recs)
            with_r, turns = reasoning_share(ok_recs)
            share = (with_r / turns) if turns else 0.0
            log(f"\n##### smoke {arm['arm']}: {len(recs)} episodes, {len(ok_recs)} not errored, scores "
                f"{[r.get('score') for r in recs]}, tool calls {calls}, assistant turns with reasoning "
                f"{with_r}/{turns} ({100 * share:.0f}%)")
            if recs:
                te.show_transcript(recs[0])
            ctx.smoke[arm["arm"]] = {"episodes": len(recs), "not_errored": len(ok_recs), "tool_calls": calls,
                                     "turns": turns, "turns_with_reasoning": with_r, "reasoning_share": share}
            if not recs or not ok_recs:
                problems.append(f"{arm['arm']}: no episode finished without error "
                                f"({recs[0].get('error') if recs else 'no episodes'})")
            elif calls == 0:
                problems.append(f"{arm['arm']}: no tool call in any episode")
            elif arm["arm"] == "think" and with_r == 0:
                problems.append("think: no assistant turn with reasoning_content in any smoke game "
                                "(the think format does not round-trip)")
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


# ---------------------------------------------------------------- playing (sampling per arm)

def _gpu_arms(ctx, arms, gpu, shard_idx, env, seeds, out_root, deadline_abs, episode_timeout, label, merged=False):
    ths = []
    for arm in arms:
        def go(arm=arm):
            try:
                workers = arm["workers_merged"] if merged else arm["workers"]
                te._play(ctx, arm, gpu, shard_idx, env, seeds, out_root, deadline_abs, episode_timeout, label,
                         workers=min(workers, max(1, len(seeds))), sampling=arm_sampling(arm))
            except BaseException as e:
                ctx.errors.append(f"{label} {env} {arm['arm']} gpu{gpu}: {type(e).__name__}: {e}")
                log(f"[{label}/{env}/{arm['arm']}/gpu{gpu}] FAILED: {type(e).__name__}: {e}")
                traceback.print_exc()
        t = threading.Thread(target=go)
        t.start()
        ths.append(t)
    for t in ths:
        t.join()


def run_phase(ctx: te.Ctx, env: str, seeds: list, gpus: list, adapters: dict, out_root: Path, *, deadline_min: float,
              episode_timeout: float, label: str):
    """te.run_phase with each arm's own sampling (think keeps its reasoning in the history). Seeds are dealt over
    the GPUs (shard j = seeds[j::n]); lora mode needs the servers running, merged mode serves each model in turn."""
    arms = te.available_arms(ctx, adapters)
    shards = {g: list(seeds)[j::len(gpus)] for j, g in enumerate(gpus)}
    deadline_abs = time.time() + 60 * deadline_min
    log(f"[{label}] phase {env}: {len(seeds)} seeds on GPUs {gpus}, arms {[a['arm'] for a in arms]}, "
        f"mode {ctx.mode}, no new episode after {deadline_min:.0f} min")

    def play_group(group, merged):
        ths = [threading.Thread(target=_gpu_arms, args=(ctx, group, g, j, env, shards[g], out_root, deadline_abs,
                                                        episode_timeout, label, merged))
               for j, g in enumerate(gpus)]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
    if ctx.mode == "lora":
        play_group(arms, False)
        return
    te.merge_adapters(ctx, adapters)
    for model_key in ("base", *adapters):
        if model_key != "base" and model_key not in ctx.merged:
            continue
        group = [a for a in arms if a["model"] == model_key]
        if not group:
            continue
        if time.time() >= deadline_abs:
            log(f"[{label}] deadline passed before {model_key}")
            break
        if not te.start_merged(ctx, gpus, model_key, f"{label}_{env}_{model_key}"):
            ctx.errors.append(f"{label} {env}: server for {model_key} did not start")
            continue
        try:
            play_group(group, True)
        finally:
            te.stop_servers(ctx)


# ---------------------------------------------------------------- serve, evaluate, reports

def _n_lines(path: Path) -> int:
    with open(path) as f:
        return sum(1 for line in f if line.strip())


def locate_data(ctx: te.Ctx, input_root=DATA_INPUT_ROOT) -> Optional[Path]:
    """The folder holding think.jsonl, nodeal.jsonl and stats.json: ctx.data_dir when the files are there (local
    runs, tests), else the first folder under `input_root` that has all three (the attached Kaggle dataset; its
    mount path differs between Kaggle layouts, hence the search). Sets ctx.data_dir; None when not found."""
    cands = [Path(ctx.data_dir)]
    root = Path(input_root)
    if root.exists():
        cands += sorted(p.parent for p in root.rglob(DATA_FILES[0]))
    for d in cands:
        if all((d / n).is_file() for n in DATA_FILES):
            ctx.data_dir = d
            return d
    return None


def stage_setup(ctx: te.Ctx):
    # the data first: without it nothing below is worth the GPU minutes
    d = locate_data(ctx)
    if d is None:
        ctx.halt(f"training data not found: none of {DATA_FILES} under {ctx.data_dir} or {DATA_INPUT_ROOT} "
                 "(is the dataset attached to the kernel?)")
        return
    stats = json.loads((d / "stats.json").read_text())
    th(ctx)["data_stats"] = stats
    th(ctx)["data_dir"] = str(d)
    for name in ARMS:
        n, want = _n_lines(d / f"{name}.jsonl"), (stats.get("sets", {}).get(name) or {}).get("n")
        log(f"data {name}: {n} games in {d / (name + '.jsonl')} (stats.json says {want})")
        if want is not None and n != want:
            ctx.halt(f"data {name}: {n} games in the file, stats.json says {want}: the dataset is incomplete")
            return
    te.stage_setup(ctx)


def stage_serve(ctx: te.Ctx):
    te.stage_serve(ctx)


def stage_eval(ctx: te.Ctx):
    """styles seeds 0..299 for both arms, then one-deal 0..99; each phase runs to the deadline (the time left
    before the reserve) and stops cleanly, whatever was played is reported."""
    gpus = ctx.gpus or [0]
    for ph in ctx.phases:
        left = ctx.minutes_left() - ctx.reserve_min
        if left < max(5, ph["need_min"]):
            log(f"skipping {ph['env']}: {left:.0f} min left before the reserve, needs {ph['need_min']}")
            ctx.phase_log.append({"env": ph["env"], "skipped": f"{left:.0f} min left"})
            continue
        t0 = ctx.minutes_used()
        if ctx.mode == "lora" and not ctx.servers:
            if not te.serve_lora(ctx, gpus, ctx.adapters, tag="final"):
                ctx.mode = "merged"
        run_phase(ctx, ph["env"], ph["seeds"], gpus, ctx.adapters, ctx.runs_dir, deadline_min=left,
                  episode_timeout=ph["episode_timeout"], label="eval")
        ctx.phase_log.append({"env": ph["env"], "start_min": round(t0, 1), "end_min": round(ctx.minutes_used(), 1)})
        log(f"phase {ph['env']} done in {ctx.minutes_used() - t0:.1f} min")
    te.stop_servers(ctx)


def stage_reports(ctx: te.Ctx):
    te.stage_reports(ctx, pairs=PAIRS)


# ---------------------------------------------------------------- finalize

def zip_adapters(ctx: te.Ctx):
    """Only the final adapters (not the epoch checkpoints)."""
    for n in ARMS:
        d = ctx.work / "train" / n / "final"
        if d.exists():
            try:
                shutil.make_archive(str(ctx.work / f"adapter_{n}"), "zip", d)
            except BaseException as e:
                log(f"zip of {n} failed: {e}")


def cleanup_weights(ctx: te.Ctx):
    """Keep the output small: no epoch checkpoints, no smoke adapter weights, no merged models."""
    targets = list((ctx.work / "train").glob("*/epoch-*")) + list((ctx.work / "smoke" / "train").glob("*/epoch-*"))
    targets += list((ctx.work / "smoke" / "train").glob("*/final"))
    targets += [ctx.work / "merged"]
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
        train_dirs = {n: ctx.work / "train" / n for n in ARMS if (ctx.work / "train" / n).exists()}
        t = th(ctx)
        think_facts = {"max_len": t["max_len"], "max_len_decision": t["max_len_decision"],
                       "train_limits_min": t["train_limits_min"], "data_stats": t["data_stats"],
                       "sampling_per_arm": sampling_per_arm(), "training_meta": None,
                       "pairs": [list(p) for p in PAIRS]}
        try:
            think_facts["training_meta"] = training_meta(ctx)
            for env in envs:
                for arm in arms:
                    sm.merge_shards(ctx.runs_dir, env, arm)
            summary = sm.summarize(
                ctx.runs_dir, arms, envs, te.HELDOUT, train_dirs=train_dirs, versions=ctx.versions,
                timings={**ctx.timings, "total": round(ctx.minutes_used(), 2)}, errors=ctx.errors, pairs=PAIRS,
                extra={"commit": ctx.commit, "budget_min": ctx.budget_min, "n_gpus": ctx.n_gpus,
                       "serve_mode": ctx.mode, "halted": ctx.halted, "smoke": ctx.smoke, "phases": ctx.phase_log,
                       "sampling": sampling_per_arm(), "base_model": te.BASE,
                       "adapters": {k: str(v) for k, v in ctx.adapters.items()},
                       "vllm_install_ok": ctx.vllm_ok, "torch_ok": ctx.torch_ok, "think_run": think_facts,
                       "max_len_decision": t["max_len_decision"], "data_stats": t["data_stats"],
                       "pairs": [list(p) for p in PAIRS]})
        except BaseException as ex:
            summary = {"commit": ctx.commit, "versions": ctx.versions, "stage_errors": ctx.errors,
                       "summarize_failed": f"{type(ex).__name__}: {ex}", "halted": ctx.halted, "smoke": ctx.smoke,
                       "think_run": think_facts, "max_len_decision": t["max_len_decision"],
                       "data_stats": t["data_stats"], "pairs": [list(p) for p in PAIRS]}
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
