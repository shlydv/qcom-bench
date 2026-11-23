"""Build the Kaggle kernel of the training proof.

    python kaggle/build_train_eval.py [--data-dir training/data/v1]

writes kaggle/02_train_eval/02_train_eval.ipynb and kernel-metadata.json (id
shlydv/one-deal-train-eval, private, GPU T4 x2, internet on). The notebook embeds as a base64
tar.gz: src/one_deal/**, src/one_deal_training/*, kaggle/qwen_client.py, kaggle/train_eval.py, the
Qwen3 tokenizer-config fixture and the two data files (filtered.jsonl, control.jsonl) plus
stats.json from --data-dir. Same conventions as kaggle/build.py (fixed mtimes, no owner names,
commit stamp with `+dirty`); its setup and install cells are reused. Pushing is done by the repo
owner with the Kaggle CLI.
"""

from __future__ import annotations

import argparse
import base64
import gzip
import lzma
import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build as first  # noqa: E402  (kaggle/build.py: setup/install cells, notebook cell helper)

ROOT = first.ROOT
OUT_NAME = "02_train_eval"
KERNEL_ID = "shlydv/one-deal-train-eval"
KERNEL_TITLE = "one-deal-train-eval"
BUDGET_MIN = 510  # 8.5 hours


def payload_files(root: Path = ROOT, data_dir: str = "training/data/v1") -> list:
    files = sorted((root / "src" / "one_deal").rglob("*.py"))
    files += sorted((root / "src" / "one_deal_training").glob("*.py"))
    files += [root / "kaggle" / "qwen_client.py", root / "kaggle" / "train_eval.py",
              root / "kaggle" / "fixtures" / "qwen3_4b_tokenizer_config.json"]
    files += [root / data_dir / n for n in ("filtered.jsonl", "control.jsonl", "stats.json")]
    missing = [f for f in files if not f.exists()]
    if missing:
        raise FileNotFoundError(f"missing payload files: {[str(m) for m in missing]}")
    return [f.relative_to(root).as_posix() for f in files]


def make_payload(root: Path = ROOT, data_dir: str = "training/data/v1") -> str:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tf:
        for rel in payload_files(root, data_dir):
            data = (root / rel).read_bytes()
            info = tarfile.TarInfo(rel)
            info.size = len(data)
            info.mtime = 0
            info.mode = 0o644
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            tf.addfile(info, io.BytesIO(data))
    # xz, not gzip: the training data is ~15 MB of repetitive JSON; xz halves the notebook size, and
    # Kaggle rejects a notebook source much above 1 MB.
    return base64.b64encode(lzma.compress(buf.getvalue(), preset=9 | lzma.PRESET_EXTREME)).decode("ascii")


def git_stamp(root: Path = ROOT) -> tuple:
    def git(*args):
        return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=30)
    try:
        head = git("rev-parse", "--short=12", "HEAD")
        if head.returncode != 0:
            return "unknown", "unknown"
        when = git("log", "-1", "--format=%cI").stdout.strip()
        dirty = git("status", "--porcelain", "--", ".", f":(exclude)kaggle/{OUT_NAME}",
                    f":(exclude)kaggle/{first.OUT_NAME}").stdout.strip()
        return head.stdout.strip() + ("+dirty" if dirty else ""), when
    except (OSError, subprocess.SubprocessError):
        return "unknown", "unknown"


# ---------------------------------------------------------------- notebook cells

CELL_UNPACK = r'''# CELL 3: unpack the embedded code and data and import the stages
PAYLOAD = "__PAYLOAD__"
import base64
import io
import tarfile

REPO = WORK / "repo"
CTX = None
try:
    if REPO.exists():
        shutil.rmtree(REPO)
    REPO.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(base64.b64decode(PAYLOAD)), mode="r:xz") as tf:
        names = tf.getnames()
        if any(n.startswith("/") or ".." in n.split("/") for n in names):
            raise RuntimeError(f"unsafe path in payload: {names}")
        if hasattr(tarfile, "data_filter"):
            tf.extractall(REPO, filter="data")
        else:
            tf.extractall(REPO)
    log(f"unpacked {len(names)} files to {REPO}")
    sys.path[:0] = [str(REPO / "src"), str(REPO / "kaggle")]
    import one_deal
    import qwen_client
    import train_eval
    CTX = train_eval.Ctx(work=WORK, repo=REPO, start=START, budget_min=BUDGET_MIN, commit=COMMIT, n_gpus=N_GPUS,
                         vllm_ok=VLLM_OK, torch_ok=TORCH_OK, versions=VERSIONS, data_dir=REPO / "__DATA_DIR__")
    log(f"imported train_eval; GPUs {CTX.gpus}; data {CTX.data_dir}; arms {[a['arm'] for a in CTX.arms]}")
except BaseException as e:
    log(f"unpack/import failed: {type(e).__name__}: {e}")
    traceback.print_exc()
'''

CELL_DEPS = r'''# CELL 4: peft + accelerate (constrained so torch/transformers/vllm stay as vLLM left them); record versions
if CTX is not None:
    CTX.stage("1. setup: peft, versions", lambda: train_eval.stage_setup(CTX), need_min=CTX.reserve_min + 10)
'''

CELL_SMOKE = r'''# CELL 5: smoke: train 30 steps on 16 games per adapter, serve, play 3 games per arm. A failure halts the run.
if CTX is not None:
    CTX.stage("2. smoke", lambda: train_eval.stage_smoke(CTX), need_min=CTX.reserve_min + 120)
'''

CELL_TRAIN = r'''# CELL 6: train the `filtered` and `control` adapters at once, one per GPU (3 epochs, wall-clock limited)
if CTX is not None:
    CTX.stage("3. train both adapters", lambda: train_eval.stage_train(CTX),
              need_min=CTX.reserve_min + CTX.eval_min_after_train + 20)
'''

CELL_SERVE = r'''# CELL 7: one vllm server per GPU with the base model and both adapters (merged-weights fallback)
if CTX is not None:
    CTX.stage("4. serve", lambda: train_eval.stage_serve(CTX), need_min=CTX.reserve_min + 15)
'''

CELL_EVAL = r'''# CELL 8: four arms on styles seeds 0..299, then one-deal 0..99, then shelf 0..19 if time remains
if CTX is not None:
    CTX.stage("5. evaluate", lambda: train_eval.stage_eval(CTX), need_min=CTX.reserve_min + 10)
'''

CELL_REPORT = r'''# CELL 9: merge shards, one report per arm and environment, results table
if CTX is not None:
    CTX.stage("6. reports", lambda: train_eval.stage_reports(CTX))
'''

CELL_FINAL = r'''# CELL 10: always: stop servers and training, copy logs, zip adapters, write summary.json
try:
    if CTX is not None:
        train_eval.finalize(CTX)
    else:
        (WORK / "summary.json").write_text(json.dumps(
            {"commit": COMMIT, "versions": VERSIONS, "vllm_install_ok": VLLM_OK, "torch_ok": TORCH_OK,
             "error": "payload not unpacked or not imported; nothing ran"}, indent=2) + "\n")
        log(f"no context: minimal summary written to {WORK / 'summary.json'}")
except BaseException as e:
    log(f"finalize failed: {type(e).__name__}: {e}")
    traceback.print_exc()
    try:
        (WORK / "summary.json").write_text(json.dumps(
            {"commit": COMMIT, "versions": VERSIONS, "error": f"finalize failed: {e}"}, indent=2) + "\n")
    except Exception:
        pass
finally:
    log(f"total minutes: {(time.time() - START) / 60:.1f}")
'''

MD_INTRO = """# one-deal training proof: do the best teacher games teach more than random ones?

Generated by `kaggle/build_train_eval.py` (commit `__COMMIT__`); do not edit by hand.
Qwen3-1.7B gets two LoRA adapters trained on the same number of teacher games per stratum:
`filtered` (top share by score) and `control` (random). Four arms (base with thinking, base without,
filtered, control) then play styles seeds 0..299 (the held-out style `impatient` included),
one-deal seeds 0..99 and, if time remains, shelf seeds 0..19, served by vLLM.
Outputs: `summary.json`, `runs/<env>/<arm>/`, `train/<adapter>/`, `adapter_*.zip`, `logs/`, `smoke_result.json`.
Stages: setup, smoke (a failure stops the run), train, serve, evaluate, reports, finalize.
"""


def build_notebook(root: Path = ROOT, out_dir: Path = None, data_dir: str = "training/data/v1") -> tuple:
    out_dir = Path(out_dir) if out_dir else root / "kaggle" / OUT_NAME
    commit, when = git_stamp(root)
    payload = make_payload(root, data_dir)
    sub = lambda s: s.replace("__COMMIT__", commit).replace("__COMMIT_DATE__", when)
    setup = first.CELL_SETUP
    for old, new in (("BUDGET_MIN = 110", f"BUDGET_MIN = {BUDGET_MIN}"),
                     ("one-deal first run", "one-deal train+eval")):
        if old not in setup:
            raise RuntimeError(f"kaggle/build.py CELL_SETUP changed: {old!r} not found")
        setup = setup.replace(old, new)
    cells = [first._cell(sub(MD_INTRO), "markdown"), first._cell(sub(setup)), first._cell(first.CELL_INSTALL),
             first._cell(CELL_UNPACK.replace("__PAYLOAD__", payload).replace("__DATA_DIR__", data_dir)), first._cell(CELL_DEPS),
             first._cell(CELL_SMOKE), first._cell(CELL_TRAIN), first._cell(CELL_SERVE), first._cell(CELL_EVAL),
             first._cell(CELL_REPORT), first._cell(CELL_FINAL)]
    nb = {"cells": cells, "nbformat": 4, "nbformat_minor": 5,
          "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
                       "language_info": {"name": "python"},
                       "kaggle": {"accelerator": "nvidiaTeslaT4", "isGpuEnabled": True,
                                  "isInternetEnabled": True, "language": "python", "sourceType": "notebook"}}}
    meta = {"id": KERNEL_ID, "title": KERNEL_TITLE, "code_file": f"{OUT_NAME}.ipynb", "language": "python",
            "kernel_type": "notebook", "is_private": True, "enable_gpu": True, "enable_internet": True,
            "machine_shape": "NvidiaTeslaT4", "dataset_sources": [], "competition_sources": [],
            "kernel_sources": [], "model_sources": []}
    out_dir.mkdir(parents=True, exist_ok=True)
    nb_path, meta_path = out_dir / f"{OUT_NAME}.ipynb", out_dir / "kernel-metadata.json"
    nb_path.write_text(json.dumps(nb, indent=1) + "\n")
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")
    return nb_path, meta_path, commit


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default="training/data/v1", help="folder (under the repo) with filtered.jsonl etc.")
    a = ap.parse_args(argv)
    nb, meta, commit = build_notebook(data_dir=a.data_dir)
    print(f"wrote {nb.relative_to(ROOT)} ({nb.stat().st_size:,} bytes) and {meta.relative_to(ROOT)}; commit {commit}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
