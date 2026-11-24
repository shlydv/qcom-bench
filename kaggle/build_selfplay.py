"""Build the Kaggle kernel of run 2 (self-play: best-of-K vs random-of-K games of the run-1 student).

    python kaggle/build_selfplay.py

writes kaggle/03_selfplay/03_selfplay.ipynb and kernel-metadata.json (id shlydv/one-deal-selfplay,
private, GPU T4, internet on, kernel source shlydv/one-deal-train-eval for the s0 adapter). The notebook
embeds as a base64 tar.xz: src/one_deal/**, src/one_deal_training/*, kaggle/qwen_client.py,
kaggle/train_eval.py, kaggle/selfplay.py and the Qwen3 tokenizer-config fixture; no training data (the
games are generated in the notebook). Same conventions as kaggle/build_train_eval.py, whose helpers and
setup/install cells are reused.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import lzma
import subprocess
import sys
import tarfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build as first  # noqa: E402
import build_train_eval as run1  # noqa: E402

ROOT = first.ROOT
OUT_NAME = "03_selfplay"
KERNEL_ID = "shlydv/one-deal-selfplay"
KERNEL_TITLE = "one-deal-selfplay"
KERNEL_SOURCES = ["shlydv/one-deal-train-eval"]
BUDGET_MIN = 450


def payload_files(root: Path = ROOT) -> list:
    files = sorted((root / "src" / "one_deal").rglob("*.py"))
    files += sorted((root / "src" / "one_deal_training").glob("*.py"))
    files += [root / "kaggle" / "qwen_client.py", root / "kaggle" / "train_eval.py", root / "kaggle" / "selfplay.py",
              root / "kaggle" / "fixtures" / "qwen3_4b_tokenizer_config.json"]
    missing = [f for f in files if not f.exists()]
    if missing:
        raise FileNotFoundError(f"missing payload files: {[str(m) for m in missing]}")
    return [f.relative_to(root).as_posix() for f in files]


def make_payload(root: Path = ROOT) -> str:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tf:
        for rel in payload_files(root):
            data = (root / rel).read_bytes()
            info = tarfile.TarInfo(rel)
            info.size = len(data)
            info.mtime = 0
            info.mode = 0o644
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            tf.addfile(info, io.BytesIO(data))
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
                    f":(exclude)kaggle/{run1.OUT_NAME}", f":(exclude)kaggle/{first.OUT_NAME}").stdout.strip()
        return head.stdout.strip() + ("+dirty" if dirty else ""), when
    except (OSError, subprocess.SubprocessError):
        return "unknown", "unknown"


# ---------------------------------------------------------------- notebook cells

CELL_UNPACK = r'''# CELL 3: unpack the embedded code and import the stages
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
    import selfplay
    CTX = selfplay.make_ctx(work=WORK, repo=REPO, start=START, budget_min=BUDGET_MIN, commit=COMMIT, n_gpus=N_GPUS,
                            vllm_ok=VLLM_OK, torch_ok=TORCH_OK, versions=VERSIONS)
    log(f"imported selfplay; GPUs {CTX.gpus}; arms {[a['arm'] for a in CTX.arms]}")
except BaseException as e:
    log(f"unpack/import failed: {type(e).__name__}: {e}")
    traceback.print_exc()
'''

CELL_SETUP_STAGE = r'''# CELL 4: peft + accelerate (constrained so torch/transformers/vllm stay as vLLM left them); record versions
if CTX is not None:
    CTX.stage("1. setup: peft, versions", lambda: selfplay.stage_setup(CTX), need_min=CTX.reserve_min + 10)
'''

CELL_LOCATE = r'''# CELL 5: find run 1's control adapter (s0) under /kaggle/input and copy it to the work folder; halt if missing
if CTX is not None:
    CTX.stage("2. locate s0", lambda: selfplay.stage_locate_s0(CTX))
'''

CELL_SMOKE = r'''# CELL 6: smoke: s0 plays 2 reps x 4 seeds, tiny data set, 30-step training of best and random, 2 games per arm
if CTX is not None:
    CTX.stage("3. smoke", lambda: selfplay.stage_smoke(CTX), need_min=CTX.reserve_min + 60)
'''

CELL_GENERATE = r'''# CELL 7: s0 plays 600 training scenarios 4 times each (temperature 0.8), on both GPUs
if CTX is not None:
    CTX.stage("4. generate", lambda: selfplay.stage_generate(CTX),
              need_min=CTX.reserve_min + selfplay.GEN_AFTER_RESERVE_MIN + CTX.eval_min_after_train + 15)
'''

CELL_DATA = r'''# CELL 8: per scenario the best game (best) and a random game (random) of the 4; halts if too few games
if CTX is not None:
    CTX.stage("5. build data", lambda: selfplay.stage_build_data(CTX))
'''

CELL_TRAIN = r'''# CELL 9: train `best` and `random` at once, one per GPU (3 epochs, wall-clock limited)
if CTX is not None:
    CTX.stage("6. train best and random", lambda: selfplay.stage_train(CTX),
              need_min=CTX.reserve_min + CTX.eval_min_after_train + 20)
'''

CELL_SERVE = r'''# CELL 10: one vllm server per GPU with the base model and the adapters s0, best, random
if CTX is not None:
    CTX.stage("7. serve", lambda: selfplay.stage_serve(CTX), need_min=CTX.reserve_min + 15)
'''

CELL_EVAL = r'''# CELL 11: s0, best, random on styles seeds 0..299, then one-deal 0..99 if time remains
if CTX is not None:
    CTX.stage("8. evaluate", lambda: selfplay.stage_eval(CTX), need_min=CTX.reserve_min + 10)
'''

CELL_REPORT = r'''# CELL 12: merge shards, one report per arm and environment, results table with the three pairs
if CTX is not None:
    CTX.stage("9. reports", lambda: selfplay.stage_reports(CTX))
'''

CELL_FINAL = r'''# CELL 13: always: stop servers and training, copy logs, zip the two final adapters, write summary.json
try:
    if CTX is not None:
        selfplay.finalize(CTX)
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

MD_INTRO = """# one-deal run 2: does picking the best of several games per scenario teach more than picking a random one?

Generated by `kaggle/build_selfplay.py` (commit `__COMMIT__`); do not edit by hand.

In run 1 a small model (Qwen3-1.7B) was trained on a teacher's games two ways, the top 40% by score and a random
40%, and the two came out equal. About half of the score spread between games comes from the scenario, not from
the play, so "top games" partly meant "easy scenarios". This run removes that. The student trained in run 1 (its
`control` adapter, called `s0`, read from the `one-deal-train-eval` kernel output) plays each of 600 training
scenarios 4 times. One new adapter is trained on the best of the 4 games per scenario (`best`), another on a random
one of the 4 (`random`): same scenarios, same number of games, only the choice within a scenario differs.
Then `s0`, `best` and `random` play the same evaluation seeds (styles 0..299, one-deal 0..99).

Outputs: `summary.json`, `runs/<env>/<arm>/`, `gen/`, `data/`, `adapter_best.zip`, `adapter_random.zip`, `logs/`,
`smoke_result.json`. Stages: setup, locate s0, smoke (a failure stops the run), generate, build data, train, serve,
evaluate, reports, finalize.
"""


def build_notebook(root: Path = ROOT, out_dir: Path = None) -> tuple:
    out_dir = Path(out_dir) if out_dir else root / "kaggle" / OUT_NAME
    commit, when = git_stamp(root)
    payload = make_payload(root)
    sub = lambda s: s.replace("__COMMIT__", commit).replace("__COMMIT_DATE__", when)
    setup = first.CELL_SETUP
    for old, new in (("BUDGET_MIN = 110", f"BUDGET_MIN = {BUDGET_MIN}"),
                     ("one-deal first run", "one-deal selfplay")):
        if old not in setup:
            raise RuntimeError(f"kaggle/build.py CELL_SETUP changed: {old!r} not found")
        setup = setup.replace(old, new)
    cells = [first._cell(sub(MD_INTRO), "markdown"), first._cell(sub(setup)), first._cell(first.CELL_INSTALL),
             first._cell(CELL_UNPACK.replace("__PAYLOAD__", payload)), first._cell(CELL_SETUP_STAGE),
             first._cell(CELL_LOCATE), first._cell(CELL_SMOKE), first._cell(CELL_GENERATE), first._cell(CELL_DATA),
             first._cell(CELL_TRAIN), first._cell(CELL_SERVE), first._cell(CELL_EVAL), first._cell(CELL_REPORT),
             first._cell(CELL_FINAL)]
    nb = {"cells": cells, "nbformat": 4, "nbformat_minor": 5,
          "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
                       "language_info": {"name": "python"},
                       "kaggle": {"accelerator": "nvidiaTeslaT4", "isGpuEnabled": True,
                                  "isInternetEnabled": True, "language": "python", "sourceType": "notebook"}}}
    meta = {"id": KERNEL_ID, "title": KERNEL_TITLE, "code_file": f"{OUT_NAME}.ipynb", "language": "python",
            "kernel_type": "notebook", "is_private": True, "enable_gpu": True, "enable_internet": True,
            "machine_shape": "NvidiaTeslaT4", "dataset_sources": [], "competition_sources": [],
            "kernel_sources": list(KERNEL_SOURCES), "model_sources": []}
    out_dir.mkdir(parents=True, exist_ok=True)
    nb_path, meta_path = out_dir / f"{OUT_NAME}.ipynb", out_dir / "kernel-metadata.json"
    nb_path.write_text(json.dumps(nb, indent=1) + "\n")
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")
    return nb_path, meta_path, commit


def main(argv=None) -> int:
    argparse.ArgumentParser().parse_args(argv)
    nb, meta, commit = build_notebook()
    print(f"wrote {nb.relative_to(ROOT)} ({nb.stat().st_size:,} bytes) and {meta.relative_to(ROOT)}; commit {commit}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
