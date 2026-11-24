"""Stages of the training-proof run (embedded in the notebook payload; see kaggle/build_train_eval.py).

    setup -> smoke -> train both adapters -> serve -> evaluate -> reports -> finalize

Qwen3-1.7B, two LoRA adapters (`filtered`, `control`) trained in parallel (one subprocess and one
GPU each, `python -m one_deal_training.lora_train`), then one `vllm serve` per GPU with the base
model and both adapters, and four arms played through `run_many` with the Qwen client:
base-think, base-nothink, filtered, control. If vLLM cannot serve the adapters, each adapter is
merged into a copy of the base weights and the three models are served one after another.

Every stage goes through `Ctx.stage` (time budget, exceptions caught and recorded), so a failing
stage never stops the notebook; a failed smoke test halts the later stages; `finalize` always
runs. Heavy imports (torch, transformers, peft, vllm) happen only in subprocesses or lazily.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
from pathlib import Path
from typing import Callable, Optional

import qwen_client as qc
from one_deal.runs import report, run_many
from one_deal_training import summary as sm

BASE = "Qwen/Qwen3-1.7B"
HELDOUT = "impatient"
SAMPLING = {"max_tokens": 4096, "temperature": 0.6, "top_p": 0.95, "top_k": 20, "keep_reasoning_turns": 1}
MAX_MODEL_LEN = 16384
HEALTH_TIMEOUT_MIN = 25
BASE_PORT = 8000
LORA_RANK = 16
RESERVE_MIN = 25          # kept free at the end: running episodes finish, reports, zips
TRAIN_MAX_MIN = 210       # wall clock limit of one training run
EVAL_MIN_AFTER_TRAIN = 150  # training is cut short so that this much time is left for serve + styles eval
SMOKE_SEEDS = (0, 1, 2)

# arm -> model name in the request, thinking flag, episodes in flight per GPU (vLLM batches them)
ARMS = [
    {"arm": "base-think", "model": "base", "enable_thinking": True, "workers": 12, "workers_merged": 16},
    {"arm": "base-nothink", "model": "base", "enable_thinking": False, "workers": 6, "workers_merged": 12},
    {"arm": "filtered", "model": "filtered", "enable_thinking": True, "workers": 4, "workers_merged": 16},
    {"arm": "control", "model": "control", "enable_thinking": True, "workers": 4, "workers_merged": 16},
]
# evaluation phases in priority order: env, seeds, episode timeout (s), minutes that must be left to start it
PHASES = [
    {"env": "styles", "seeds": list(range(300)), "episode_timeout": 900, "need_min": 0},
    {"env": "one-deal", "seeds": list(range(100)), "episode_timeout": 900, "need_min": 20},
    {"env": "shelf", "seeds": list(range(20)), "episode_timeout": 1500, "need_min": 45},
]


def log(*a):
    print(*a, flush=True)


class Ctx:
    def __init__(self, *, work, repo, start: float, budget_min: float, commit: str, n_gpus: int, vllm_ok: bool,
                 torch_ok: bool, versions: dict, reserve_min: float = RESERVE_MIN, train_max_min: float = TRAIN_MAX_MIN,
                 eval_min_after_train: float = EVAL_MIN_AFTER_TRAIN, smoke_seeds=SMOKE_SEEDS, phases=None,
                 arms=None, data_dir=None, fixture=None, backend_runner: Optional[Callable] = None):
        self.work = Path(work)
        self.repo = Path(repo)
        self.start, self.budget_min, self.commit = start, budget_min, commit
        self.n_gpus, self.vllm_ok, self.torch_ok = n_gpus, vllm_ok, torch_ok
        self.versions = dict(versions)
        self.reserve_min, self.train_max_min = reserve_min, train_max_min
        self.eval_min_after_train = eval_min_after_train
        self.smoke_seeds = list(smoke_seeds)
        self.phases = phases or PHASES
        self.arms = arms or ARMS
        self.data_dir = Path(data_dir) if data_dir else self.repo / "training" / "data" / "v1"
        self.fixture = fixture or str(self.repo / "kaggle" / "fixtures" / "qwen3_4b_tokenizer_config.json")
        self.gpus = list(range(min(2, n_gpus)))
        self.mode = "lora"          # "lora" (one server, adapters by model name) or "merged" (fallback)
        self.servers = {}           # gpu -> {"proc", "port", "log", "served"}
        self.merged = {}            # adapter name -> merged weights dir
        self.adapters = {}          # name -> final adapter dir (set by stage_train)
        self.train_procs = {}
        self.render = None
        self.halted = None          # reason, set by a failed smoke test
        self.errors = []
        self.timings = {}
        self.phase_log = []
        self.smoke = {}
        self.adapters_smoke = {}
        self.log_dir = self.work / "logs"
        self.runs_dir = self.work / "runs"

    def minutes_used(self) -> float:
        return (time.time() - self.start) / 60

    def minutes_left(self) -> float:
        return self.budget_min - self.minutes_used()

    def stage(self, name: str, fn: Callable, need_min: float = 0.0):
        left = self.minutes_left()
        log(f"\n=== {name}  (t+{self.minutes_used():.1f} min, {left:.1f} min left) ===")
        if self.halted:
            log(f"SKIPPED: run halted ({self.halted})")
            return None
        if left < need_min:
            log(f"SKIPPED: needs {need_min:.0f} min, {left:.1f} left")
            return None
        t0 = time.time()
        try:
            return fn()
        except BaseException as e:  # KeyboardInterrupt included: finalize must still run
            self.errors.append(f"{name}: {type(e).__name__}: {e}")
            log(f"STAGE FAILED: {name}: {type(e).__name__}: {e}")
            traceback.print_exc()
            return None
        finally:
            self.timings[name] = round((time.time() - t0) / 60, 2)

    def halt(self, reason: str):
        self.halted = reason
        self.errors.append(f"HALTED: {reason}")
        log(f"HALT: {reason}")
        try:
            self.work.mkdir(parents=True, exist_ok=True)
            (self.work / "halted.txt").write_text(reason + "\n")
        except OSError:
            pass

    def env_for_subprocess(self, gpu: int) -> dict:
        env = dict(os.environ)
        env["CUDA_VISIBLE_DEVICES"] = str(gpu)
        env["PYTHONPATH"] = os.pathsep.join([str(self.repo / "src"), str(self.repo / "kaggle"),
                                             env.get("PYTHONPATH", "")]).rstrip(os.pathsep)
        env["TOKENIZERS_PARALLELISM"] = "false"
        env["PYTORCH_CUDA_ALLOC_CONF"] = "expandable_segments:True"
        return env


# ---------------------------------------------------------------- setup

VERSION_NAMES = ("vllm", "torch", "transformers", "peft", "accelerate", "tokenizers", "safetensors", "numpy")
VERSION_PROBE = ("import importlib.metadata as md, json\n"
                 "def v(n):\n"
                 "    try: return md.version(n)\n"
                 "    except md.PackageNotFoundError: return None\n"
                 f"print(json.dumps({{n: v(n) for n in {VERSION_NAMES!r}}}))")


def probe_versions() -> dict:
    p = subprocess.run([sys.executable, "-c", VERSION_PROBE], capture_output=True, text=True, timeout=300)
    return json.loads(p.stdout) if p.returncode == 0 and p.stdout.strip() else {}


def stage_setup(ctx: Ctx):
    """Install peft + accelerate without disturbing the torch/transformers/vllm that vLLM's install
    left (first with a constraints file; if that cannot resolve, with --no-deps), then record versions
    and check that peft imports and CUDA is usable."""
    ctx.log_dir.mkdir(parents=True, exist_ok=True)
    before = probe_versions()
    cons = ctx.work / "constraints.txt"
    cons.write_text("\n".join(f"{n}=={before[n]}" for n in ("torch", "transformers", "vllm", "numpy", "tokenizers")
                              if before.get(n)) + "\n")
    out_all = ""
    for label, cmd in (("with constraints", [sys.executable, "-m", "pip", "install", "-q", "peft", "accelerate",
                                              "-c", str(cons)]),
                       ("no-deps", [sys.executable, "-m", "pip", "install", "-q", "--no-deps", "peft", "accelerate"])):
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=20 * 60)
            rc, out = p.returncode, (p.stdout or "") + (p.stderr or "")
        except subprocess.TimeoutExpired:
            rc, out = -1, "pip install timed out"
        out_all += f"--- pip install peft accelerate ({label}): exit {rc}\n{out}\n"
        log(f"pip install peft accelerate ({label}): exit {rc}")
        if rc == 0:
            break
    (ctx.log_dir / "pip_install_peft.log").write_text(out_all)
    after = probe_versions()
    ctx.versions.update({k: v for k, v in after.items() if v})
    changed = {n: (before.get(n), after.get(n)) for n in ("torch", "transformers", "vllm")
               if before.get(n) != after.get(n)}
    log(f"versions: {after}")
    if changed:
        log(f"WARNING: the peft install changed {changed}")
        ctx.versions["peft_install_changed"] = changed
    code = ("import json, torch, peft, transformers\n"
            "print(json.dumps({'peft': peft.__version__, 'transformers': transformers.__version__, "
            "'cuda': torch.cuda.is_available(), 'devices': torch.cuda.device_count()}))")
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=900)
    if p.returncode != 0:
        raise RuntimeError(f"`import peft, torch, transformers` fails: {p.stderr[-3000:]}")
    info = json.loads(p.stdout.strip().splitlines()[-1])
    log(f"import check: {info}")
    if not info["cuda"]:
        raise RuntimeError("torch cannot see a GPU")
    ctx.versions["devices_seen_by_torch"] = info["devices"]
    ctx.versions["python"] = sys.version.split()[0]


# ---------------------------------------------------------------- training

def train_cmd(ctx: Ctx, name: str, out: Path, extra=()) -> list:
    return [sys.executable, "-m", "one_deal_training.lora_train", "--model", BASE,
            "--data", str(ctx.data_dir / f"{name}.jsonl"), "--out", str(out), "--seed", "0", *extra]


def launch_train(ctx: Ctx, name: str, gpu: int, out: Path, extra=()) -> subprocess.Popen:
    out.mkdir(parents=True, exist_ok=True)
    logf = open(out / "stdout.log", "ab", buffering=0)
    cmd = train_cmd(ctx, name, out, extra)
    logf.write(("$ CUDA_VISIBLE_DEVICES=%d %s\n" % (gpu, " ".join(cmd))).encode())
    proc = subprocess.Popen(cmd, stdout=logf, stderr=subprocess.STDOUT, env=ctx.env_for_subprocess(gpu),
                            start_new_session=True)
    proc._one_deal_log = logf
    ctx.train_procs[name] = proc
    log(f"[train {name}] started on GPU {gpu}: {' '.join(cmd[2:])}")
    return proc


def wait_train(ctx: Ctx, procs: dict, outs: dict, poll_s: float = 30, report_every_s: float = 600):
    """Wait for the processes; print the tail of each training log every `report_every_s`."""
    last = time.time()
    while any(p.poll() is None for p in procs.values()):
        time.sleep(poll_s)
        if time.time() - last >= report_every_s:
            last = time.time()
            for n, o in outs.items():
                tail = (o / "train_log.txt")
                lines = tail.read_text().splitlines()[-2:] if tail.exists() else ["(no log yet)"]
                log(f"[train {n}] t+{ctx.minutes_used():.0f} min: {' | '.join(lines)}")
    for n, p in procs.items():
        qc.stop(p, grace_s=5)
        log(f"[train {n}] exit code {p.returncode}")


def adapter_ok(d: Path) -> bool:
    return (d / "adapter_config.json").exists() and (d / "adapter_model.safetensors").exists()


def run_training(ctx: Ctx, out_root: Path, extra: list, names=("filtered", "control")) -> dict:
    """Train the adapters, one per GPU at once (one after the other with a single GPU).
    Returns {name: final adapter dir} for those that finished."""
    outs = {n: out_root / n for n in names}
    gpus = ctx.gpus or [0]
    if len(gpus) >= 2:
        procs = {n: launch_train(ctx, n, gpus[i % len(gpus)], outs[n], extra) for i, n in enumerate(names)}
        wait_train(ctx, procs, outs)
        rcs = {n: p.returncode for n, p in procs.items()}
    else:
        rcs = {}
        for n in names:
            p = launch_train(ctx, n, gpus[0], outs[n], extra)
            wait_train(ctx, {n: p}, {n: outs[n]})
            rcs[n] = p.returncode
    done = {}
    for n in names:
        fin = outs[n] / "final"
        if rcs.get(n) == 0 and adapter_ok(fin):
            done[n] = fin
        else:
            ctx.errors.append(f"training {n} failed (exit {rcs.get(n)}); see {outs[n] / 'stdout.log'}")
            log(f"[train {n}] FAILED, last output:\n{qc.tail(outs[n] / 'stdout.log', 40)}")
    return done


def stage_train(ctx: Ctx):
    n_wait = ctx.minutes_left() - ctx.reserve_min - ctx.eval_min_after_train
    limit = min(ctx.train_max_min, n_wait)
    if len(ctx.gpus) < 2:
        limit /= 2
    if limit < 20:
        raise RuntimeError(f"only {limit:.0f} min available for training; not starting")
    ctx.merged = {}  # merged copies made from the smoke adapters (fallback mode) must not be reused
    shutil.rmtree(ctx.work / "merged", ignore_errors=True)
    log(f"training both adapters: wall clock limit {limit:.0f} min each; 3 epochs, effective batch 8 games")
    done = run_training(ctx, ctx.work / "train", ["--time-limit-min", f"{limit:.1f}"])
    ctx.adapters = done
    for n, d in done.items():
        c = sm.loss_curve(d.parent)
        log(f"[train {n}] first loss {c['first']}, last loss {c['last']}, steps {c['steps_done']}/{c['total_steps']}, "
            f"stopped: {c['stopped']}")


# ---------------------------------------------------------------- prompts and clients

def get_render(ctx: Ctx):
    if ctx.render is None:
        try:
            ctx.render = qc.hf_render(BASE)
        except Exception as e:
            log(f"hf_render({BASE}) failed ({type(e).__name__}: {e}); jinja template fixture, no token counting")
            ctx.render = qc.jinja_render(ctx.fixture)
    return ctx.render


def served_name(model: str) -> str:
    return BASE if model == "base" else model


def make_client(ctx: Ctx, arm: dict, gpu: int, sampling: Optional[dict] = None):
    port = ctx.servers[gpu]["port"]
    return qc.QwenCompletionsClient(f"http://127.0.0.1:{port}/v1", served_name(arm["model"]), get_render(ctx),
                                    context_len=MAX_MODEL_LEN, enable_thinking=arm["enable_thinking"],
                                    **(SAMPLING if sampling is None else sampling))


def _post(url, body, timeout=300):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def _get(url, timeout=30):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read())


# ---------------------------------------------------------------- servers

def stop_servers(ctx: Ctx):
    for g, s in list(ctx.servers.items()):
        try:
            qc.stop(s.get("proc"))
        except BaseException as e:
            log(f"stop server on GPU {g} failed: {e}")
    ctx.servers = {}


def start_server(ctx: Ctx, gpu: int, model: str, served: list, extra=(), tag="") -> bool:
    """Start `vllm serve model` on `gpu`; true when healthy and every name in `served` answers."""
    ctx.work.mkdir(parents=True, exist_ok=True)
    port = BASE_PORT + gpu
    lp = ctx.work / "_vllm_logs" / f"vllm_gpu{gpu}_{tag or 'main'}.log"
    t0 = time.time()
    log(f"[gpu{gpu}] starting vllm serve {model} {' '.join(extra)} (log {lp})")
    proc = qc.start_vllm(model, gpu, port, lp, max_model_len=MAX_MODEL_LEN, extra_args=tuple(extra))
    ctx.servers[gpu] = {"proc": proc, "port": port, "log": str(lp), "served": list(served)}
    wait_s = max(60.0, min(HEALTH_TIMEOUT_MIN * 60, (ctx.minutes_left() - ctx.reserve_min) * 60))
    ok = qc.wait_healthy(port, wait_s, proc)
    log(f"[gpu{gpu}] vllm healthy={ok} after {(time.time() - t0) / 60:.1f} min")
    if ok:
        try:
            listed = {m["id"] for m in _get(f"http://127.0.0.1:{port}/v1/models")["data"]}
            missing = [n for n in served if n not in listed]
            if missing:
                log(f"[gpu{gpu}] /v1/models lists {sorted(listed)}; missing {missing}")
                ok = False
            for n in served:
                if ok:
                    r = _post(f"http://127.0.0.1:{port}/v1/completions",
                              {"model": n, "prompt": "Hello", "max_tokens": 2, "temperature": 0})
                    if not r.get("choices"):
                        raise RuntimeError(f"no choices from model {n}: {r}")
        except BaseException as e:
            log(f"[gpu{gpu}] model check failed: {type(e).__name__}: {e}")
            ok = False
    if not ok:
        log(f"[gpu{gpu}] vllm not usable; last 80 log lines:\n{qc.tail(lp, 80)}")
        qc.stop(proc)
        ctx.servers.pop(gpu, None)
    return ok


def serve_lora(ctx: Ctx, gpus: list, adapters: dict, tag: str = "lora") -> bool:
    """One server per GPU with the base model and all adapters (`--lora-modules name=dir ...`)."""
    stop_servers(ctx)
    extra = []
    if adapters:
        extra = ["--enable-lora", "--max-loras", str(len(adapters)), "--max-lora-rank", str(LORA_RANK),
                 "--lora-modules", *[f"{n}={d}" for n, d in adapters.items()]]
    served = [BASE, *adapters]
    res = {}
    ths = [threading.Thread(target=lambda g=g: res.__setitem__(g, start_server(ctx, g, BASE, served, extra, tag)))
           for g in gpus]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    if not all(res.get(g) for g in gpus):
        stop_servers(ctx)
        return False
    return True


def merge_adapters(ctx: Ctx, adapters: dict) -> bool:
    """Fallback: merged copies of the base weights, one per adapter, in <work>/merged/<name>."""
    ok = True
    for n, d in adapters.items():
        if n in ctx.merged:
            continue
        out = ctx.work / "merged" / n
        lp = ctx.work / "merged" / f"merge_{n}.log"
        lp.parent.mkdir(parents=True, exist_ok=True)
        with open(lp, "wb") as f:
            p = subprocess.run([sys.executable, "-m", "one_deal_training.merge", "--base", BASE, "--adapter", str(d),
                                "--out", str(out)], stdout=f, stderr=subprocess.STDOUT,
                               env=ctx.env_for_subprocess((ctx.gpus or [0])[0]), timeout=30 * 60)
        if p.returncode == 0:
            ctx.merged[n] = out
        else:
            ok = False
            log(f"merge of {n} failed:\n{qc.tail(lp, 30)}")
    return ok


def start_merged(ctx: Ctx, gpus: list, model_key: str, tag: str) -> bool:
    """Servers for one model of the merged fallback, on every GPU in `gpus`."""
    stop_servers(ctx)
    path = BASE if model_key == "base" else str(ctx.merged[model_key])
    name = served_name(model_key)
    extra = ["--served-model-name", name] if model_key != "base" else []
    res = {}
    ths = [threading.Thread(target=lambda g=g: res.__setitem__(g, start_server(ctx, g, path, [name], extra, tag)))
           for g in gpus]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    if not all(res.get(g) for g in gpus):
        stop_servers(ctx)
        return False
    return True


# ---------------------------------------------------------------- playing

def available_arms(ctx: Ctx, adapters: dict) -> list:
    return [a for a in ctx.arms if a["model"] == "base" or a["model"] in adapters]


def _play(ctx: Ctx, arm: dict, gpu: int, shard_idx: int, env: str, seeds: list, out_root: Path, deadline_abs: float,
          episode_timeout: float, label: str, workers: int, sampling: Optional[dict] = None):
    out = out_root / env / arm["arm"] / f"shard{shard_idx}"
    client = make_client(ctx, arm, gpu, sampling)
    minutes = max(0.5, (deadline_abs - time.time()) / 60)
    cfg = {"arm": arm["arm"], "request_model": served_name(arm["model"]), "serve_mode": ctx.mode, "gpu": gpu,
           "enable_thinking": arm["enable_thinking"], "sampling": client.settings(), "base_model": BASE,
           "adapter": str(ctx.adapters.get(arm["model"])) if arm["model"] != "base" else None,
           "versions": ctx.versions, "commit": ctx.commit, "label": label, "max_model_len": MAX_MODEL_LEN}
    run_many(client, seeds, out, workers=workers, deadline_minutes=minutes, model_name=arm["arm"], config=cfg,
             env=env, episode_timeout=episode_timeout,
             log=lambda s: log(f"[{label}/{env}/{arm['arm']}/gpu{gpu}] {s}"))


def _gpu_lora(ctx, arms, gpu, shard_idx, env, seeds, out_root, deadline_abs, episode_timeout, label):
    ths = []
    for arm in arms:
        def go(arm=arm):
            try:
                _play(ctx, arm, gpu, shard_idx, env, seeds, out_root, deadline_abs, episode_timeout, label,
                      workers=min(arm["workers"], max(1, len(seeds))))
            except BaseException as e:
                ctx.errors.append(f"{label} {env} {arm['arm']} gpu{gpu}: {type(e).__name__}: {e}")
                log(f"[{label}/{env}/{arm['arm']}/gpu{gpu}] FAILED: {type(e).__name__}: {e}")
                traceback.print_exc()
        t = threading.Thread(target=go)
        t.start()
        ths.append(t)
    for t in ths:
        t.join()


def run_phase(ctx: Ctx, env: str, seeds: list, gpus: list, adapters: dict, out_root: Path, *, deadline_min: float,
              episode_timeout: float, label: str):
    """Play `env` on `seeds` with every available arm. Seeds are dealt over the GPUs (shard j = seeds[j::n]).
    In lora mode the servers must be running (serve_lora); in merged mode this starts and stops
    the three models in turn."""
    arms = available_arms(ctx, adapters)
    shards = {g: list(seeds)[j::len(gpus)] for j, g in enumerate(gpus)}
    deadline_abs = time.time() + 60 * deadline_min
    log(f"[{label}] phase {env}: {len(seeds)} seeds on GPUs {gpus}, arms {[a['arm'] for a in arms]}, "
        f"mode {ctx.mode}, no new episode after {deadline_min:.0f} min")
    if ctx.mode == "lora":
        ths = [threading.Thread(target=_gpu_lora, args=(ctx, arms, g, j, env, shards[g], out_root, deadline_abs,
                                                        episode_timeout, label)) for j, g in enumerate(gpus)]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
        return
    merge_adapters(ctx, adapters)
    for model_key in ("base", *adapters):
        if model_key != "base" and model_key not in ctx.merged:
            continue
        group = [a for a in arms if a["model"] == model_key]
        if not group:
            continue
        if time.time() >= deadline_abs:
            log(f"[{label}] deadline passed before {model_key}")
            break
        if not start_merged(ctx, gpus, model_key, f"{label}_{env}_{model_key}"):
            ctx.errors.append(f"{label} {env}: server for {model_key} did not start")
            continue
        try:
            ths = []
            for j, g in enumerate(gpus):
                gr = [dict(a, workers=a["workers_merged"]) for a in group]
                ths.append(threading.Thread(target=_gpu_lora, args=(ctx, gr, g, j, env, shards[g], out_root,
                                                                     deadline_abs, episode_timeout, label)))
            for t in ths:
                t.start()
            for t in ths:
                t.join()
        finally:
            stop_servers(ctx)


# ---------------------------------------------------------------- smoke

def _short(s, n):
    s = (s or "").strip()
    return s if len(s) <= n else s[: n - 3] + "..."


def show_transcript(rec: dict, max_turns: int = 6):
    log(f"--- transcript: seed {rec['seed']} status {rec['status']} outcome {rec.get('outcome')} score "
        f"{rec.get('score')} tool errors {rec.get('tool_errors')}")
    if rec.get("error"):
        log(f"ERROR: {rec['error']}")
    shown = 0
    for m in rec.get("messages") or []:
        role = m.get("role")
        if role == "assistant":
            shown += 1
            if shown > max_turns:
                log("   ...")
                break
            if m.get("reasoning_content"):
                log(f"[assistant think {len(m['reasoning_content'])} chars] {_short(m['reasoning_content'], 200)}")
            if m.get("content"):
                log(f"[assistant text] {_short(m['content'], 300)}")
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                log(f"[assistant call] {fn.get('name')}({_short(str(fn.get('arguments')), 200)})")
        elif role == "tool":
            log(f"[tool] {_short(m.get('content'), 200)}")


def adapters_change_output(ctx: Ctx, adapters: dict) -> dict:
    """Same prompt at temperature 0 to the base model and to each adapter (lora mode, GPU 0 server):
    {name: True if the text differs from the base's}. Proves the adapters are really applied."""
    from one_deal.agent import kickoff
    from one_deal.styles.env import StyledEpisode
    from one_deal.tools import TOOL_SPECS
    ep = StyledEpisode(0)
    msgs = [{"role": "system", "content": ep.agent_brief()}, {"role": "user", "content": kickoff(ep)}]
    prompt = qc.QwenCompletionsClient("http://x", BASE, get_render(ctx)).build_prompt(msgs, TOOL_SPECS)
    port = ctx.servers[ctx.gpus[0]]["port"]

    def gen(model):
        r = _post(f"http://127.0.0.1:{port}/v1/completions",
                  {"model": model, "prompt": prompt, "max_tokens": 64, "temperature": 0, "skip_special_tokens": False})
        return r["choices"][0]["text"]
    base = gen(BASE)
    out = {}
    for n in adapters:
        t = gen(n)
        out[n] = t != base
        log(f"adapter {n}: first 120 chars {t[:120]!r} (base: {base[:120]!r})")
    return out


def stage_smoke(ctx: Ctx):
    """Train 30 steps on 16 games per adapter, serve them, play 3 styles games per arm. On any failure:
    write smoke_failure.txt and halt the later stages."""
    out_root = ctx.work / "smoke"
    why = None
    try:
        done = run_training(ctx, out_root / "train", ["--max-steps", "30", "--limit-games", "16", "--grad-accum", "2",
                                                      "--epochs", "5", "--log-every", "5", "--time-limit-min", "25"])
        ctx.smoke["trained"] = sorted(done)
        if set(done) != {"filtered", "control"}:
            raise RuntimeError(f"smoke training finished for {sorted(done)} only")
        for n, d in done.items():
            c = sm.loss_curve(d.parent)
            ctx.smoke[f"loss_{n}"] = {"first": c["first"], "last": c["last"], "skipped": c.get("skipped")}
            meta = json.loads((d.parent / "train_meta.json").read_text())
            log(f"[smoke train {n}] losses {c['curve']}, skipped optimizer steps {meta['skipped_steps']}/"
                f"{meta['steps_done']}, peak GPU memory {meta['peak_gpu_mem_gb']:.1f} GB, {meta['minutes']:.1f} min")
            if not c["last"] or c["last"][1] != c["last"][1]:
                raise RuntimeError(f"smoke training {n}: no finite loss logged ({c['curve']})")
            if meta["skipped_steps"] > meta["steps_done"] // 2:
                raise RuntimeError(f"smoke training {n}: {meta['skipped_steps']} of {meta['steps_done']} steps skipped "
                                   "by the fp16 loss scaler (overflow)")
        ctx.adapters_smoke = done
        gpus = ctx.gpus[:1] or [0]
        if ctx.minutes_left() < ctx.reserve_min + 60:
            raise RuntimeError("not enough time left after the smoke training")
        ctx.mode = "lora"
        ok = serve_lora(ctx, gpus, done, tag="smoke")
        if ok:
            diff = adapters_change_output(ctx, done)
            ctx.smoke["adapter_changes_output"] = diff
            if not any(diff.values()):
                raise RuntimeError("adapters served but the output equals the base model's: the LoRA modules are "
                                   "probably not applied")
        else:
            log("LoRA serving failed: falling back to merged weights, served one model after another")
            ctx.mode = "merged"
            if not merge_adapters(ctx, done):
                raise RuntimeError("neither LoRA serving nor merging adapters works")
        ctx.smoke["serve_mode"] = ctx.mode
        saved = ctx.adapters
        ctx.adapters = dict(done)  # config of the smoke runs names the smoke adapters
        try:
            run_phase(ctx, "styles", ctx.smoke_seeds, gpus, done, out_root / "runs", deadline_min=40,
                      episode_timeout=900, label="smoke")
        finally:
            ctx.adapters = saved
        stop_servers(ctx)
        problems = []
        for arm in available_arms(ctx, done):
            recs = sm.arm_records(out_root / "runs", "styles", arm["arm"])
            ok_recs = [r for r in recs if r.get("status") != "error"]
            calls = sum(r.get("tool_calls_total", 0) for r in ok_recs)
            log(f"\n##### smoke {arm['arm']}: {len(recs)} episodes, {len(ok_recs)} not errored, scores "
                f"{[r.get('score') for r in recs]}, tool calls {calls}")
            if recs:
                show_transcript(recs[0])
            ctx.smoke[arm["arm"]] = {"episodes": len(recs), "not_errored": len(ok_recs), "tool_calls": calls}
            if not recs or not ok_recs:
                problems.append(f"{arm['arm']}: no episode finished without error "
                                f"({recs[0].get('error') if recs else 'no episodes'})")
            elif arm["model"] != "base" and calls == 0:
                problems.append(f"{arm['arm']}: the adapter made no tool call in any episode")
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
        try:
            stop_servers(ctx)
        except BaseException:
            pass
    (ctx.work / "smoke_result.json").write_text(json.dumps(ctx.smoke, indent=2, default=str) + "\n")
    if why:
        (ctx.work / "smoke_failure.txt").write_text(why + "\n")
        ctx.halt(f"smoke test failed: {why}")


# ---------------------------------------------------------------- serve, evaluate

def stage_serve(ctx: Ctx):
    """Final servers (lora mode). In merged mode there is nothing to start here: run_phase serves each model."""
    if not ctx.adapters:
        log("no adapters trained: only the base arms will be evaluated")
    if ctx.mode == "lora":
        if not serve_lora(ctx, ctx.gpus or [0], ctx.adapters, tag="final"):
            log("LoRA serving of the final adapters failed: merged fallback")
            ctx.mode = "merged"
    log(f"serve mode: {ctx.mode}")


def stage_eval(ctx: Ctx):
    gpus = ctx.gpus or [0]
    for ph in ctx.phases:
        left = ctx.minutes_left() - ctx.reserve_min
        if left < max(5, ph["need_min"]):
            log(f"skipping {ph['env']}: {left:.0f} min left before the reserve, needs {ph['need_min']}")
            ctx.phase_log.append({"env": ph["env"], "skipped": f"{left:.0f} min left"})
            continue
        t0 = ctx.minutes_used()
        if ctx.mode == "lora" and not ctx.servers:
            if not serve_lora(ctx, gpus, ctx.adapters, tag="final"):
                ctx.mode = "merged"
        run_phase(ctx, ph["env"], ph["seeds"], gpus, ctx.adapters, ctx.runs_dir, deadline_min=left,
                  episode_timeout=ph["episode_timeout"], label="eval")
        ctx.phase_log.append({"env": ph["env"], "start_min": round(t0, 1), "end_min": round(ctx.minutes_used(), 1)})
        log(f"phase {ph['env']} done in {ctx.minutes_used() - t0:.1f} min")
    stop_servers(ctx)


def stage_reports(ctx: Ctx, pairs=None):
    arms = [a["arm"] for a in ctx.arms]
    envs = [p["env"] for p in ctx.phases]
    for env in envs:
        for arm in arms:
            d = sm.merge_shards(ctx.runs_dir, env, arm)
            if d is None:
                continue
            try:
                txt = report(d)
            except BaseException as e:
                txt = f"report failed: {type(e).__name__}: {e}"
            (d / "report.txt").write_text(txt + "\n")
            log(f"\n##### report: {env} / {arm}\n{txt}")
    s = sm.summarize(ctx.runs_dir, arms, envs, HELDOUT, pairs=pairs)
    log("\n" + sm.format_summary(s))


# ---------------------------------------------------------------- finalize

def zip_adapters(ctx: Ctx):
    for n in ("filtered", "control"):
        d = ctx.work / "train" / n
        if d.exists():
            try:
                shutil.make_archive(str(ctx.work / f"adapter_{n}"), "zip", d)
            except BaseException as e:
                log(f"zip of {n} failed: {e}")


def finalize(ctx: Ctx) -> dict:
    """Always run: stop servers and training, copy logs, zip adapters, write summary.json."""
    try:
        try:
            stop_servers(ctx)
            for p in ctx.train_procs.values():
                qc.stop(p, grace_s=5)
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
        train_dirs = {n: ctx.work / "train" / n for n in ("filtered", "control") if (ctx.work / "train" / n).exists()}
        try:
            for env in envs:
                for arm in arms:
                    sm.merge_shards(ctx.runs_dir, env, arm)
            summary = sm.summarize(
                ctx.runs_dir, arms, envs, HELDOUT, train_dirs=train_dirs, versions=ctx.versions,
                timings={**ctx.timings, "total": round(ctx.minutes_used(), 2)}, errors=ctx.errors,
                extra={"commit": ctx.commit, "budget_min": ctx.budget_min, "n_gpus": ctx.n_gpus,
                       "serve_mode": ctx.mode, "halted": ctx.halted, "smoke": ctx.smoke, "phases": ctx.phase_log,
                       "sampling": SAMPLING, "base_model": BASE, "adapters": {k: str(v) for k, v in ctx.adapters.items()},
                       "vllm_install_ok": ctx.vllm_ok, "torch_ok": ctx.torch_ok})
        except BaseException as ex:
            summary = {"commit": ctx.commit, "versions": ctx.versions, "stage_errors": ctx.errors,
                       "summarize_failed": f"{type(ex).__name__}: {ex}", "halted": ctx.halted, "smoke": ctx.smoke}
        path = ctx.work / "summary.json"
        path.write_text(json.dumps(summary, indent=2, default=str) + "\n")
        log(f"summary written to {path}")
        try:
            log(sm.format_summary(summary))
        except BaseException:
            pass
        log(f"total minutes: {ctx.minutes_used():.1f}")
    return summary
