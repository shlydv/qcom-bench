"""Build the Kaggle kernel of run 3 (think: reasoning kept in the training text vs more no-deal games).

    python kaggle/build_think.py [--data-dir training/data/v2]

writes kaggle/04_think/04_think.ipynb and kernel-metadata.json (id shlydv/one-deal-think, private, GPU
T4 x2 as in run 1's metadata, internet on, one dataset source). The notebook embeds as a base64 tar.xz:
src/one_deal/**, src/one_deal_training/*, kaggle/qwen_client.py, kaggle/train_eval.py, kaggle/think.py and
the Qwen3 tokenizer-config fixture. The data (think.jsonl, nodeal.jsonl, stats.json from --data-dir, built
by `python -m one_deal_training.think_data`) does NOT fit in a notebook: with the reasoning text the source
came to 2.3 MB and Kaggle rejects much above 1 MB. It goes to kaggle/04_think_data/ with a
dataset-metadata.json for the private dataset shlydv/one-deal-think-data, which the kernel attaches:

    kaggle datasets create -p kaggle/04_think_data      (private unless --public is passed; never pass it)
    kaggle kernels push -p kaggle/04_think              (after the dataset has finished processing)

Same conventions as kaggle/build_train_eval.py, whose helpers and setup/install cells are reused.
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
OUT_NAME = "04_think"
KERNEL_ID = "shlydv/one-deal-think"
KERNEL_TITLE = "one-deal-think"
KERNEL_SOURCES = []
BUDGET_MIN = 540
DATA_FILES = ("think.jsonl", "nodeal.jsonl", "stats.json")
DATASET_ID = "shlydv/one-deal-think-data"
DATASET_TITLE = "one-deal-think-data"
DATASET_DIR = "04_think_data"


def payload_files(root: Path = ROOT, data_dir: str = "training/data/v2") -> list:
    files = sorted((root / "src" / "one_deal").rglob("*.py"))
    files += sorted((root / "src" / "one_deal_training").glob("*.py"))
    files += [root / "kaggle" / "qwen_client.py", root / "kaggle" / "train_eval.py", root / "kaggle" / "think.py",
              root / "kaggle" / "fixtures" / "qwen3_4b_tokenizer_config.json"]
    missing = [f for f in files if not f.exists()]
    if missing:
        raise FileNotFoundError(f"missing payload files: {[str(m) for m in missing]}")
    return [f.relative_to(root).as_posix() for f in files]


def make_payload(root: Path = ROOT, data_dir: str = "training/data/v2") -> str:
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
    return base64.b64encode(lzma.compress(buf.getvalue(), preset=9 | lzma.PRESET_EXTREME)).decode("ascii")


def write_dataset(root: Path = ROOT, data_dir: str = "training/data/v2", out_dir: Path = None) -> Path:
    """kaggle/04_think_data/: the three data files and the metadata of the private dataset the kernel attaches."""
    out_dir = Path(out_dir) if out_dir else root / "kaggle" / DATASET_DIR
    src = [root / data_dir / n for n in DATA_FILES]
    missing = [f for f in src if not f.exists()]
    if missing:
        raise FileNotFoundError(f"missing data files: {[str(m) for m in missing]}")
    out_dir.mkdir(parents=True, exist_ok=True)
    for f in src:
        (out_dir / f.name).write_bytes(f.read_bytes())
    (out_dir / "dataset-metadata.json").write_text(json.dumps(
        {"title": DATASET_TITLE, "id": DATASET_ID, "licenses": [{"name": "other"}]}, indent=2) + "\n")
    return out_dir


def git_stamp(root: Path = ROOT) -> tuple:
    def git(*args):
        return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=30)
    try:
        head = git("rev-parse", "--short=12", "HEAD")
        if head.returncode != 0:
            return "unknown", "unknown"
        when = git("log", "-1", "--format=%cI").stdout.strip()
        dirty = git("status", "--porcelain", "--", ".", f":(exclude)kaggle/{OUT_NAME}",
                    f":(exclude)kaggle/{run1.OUT_NAME}", f":(exclude)kaggle/{first.OUT_NAME}",
                    ":(exclude)kaggle/03_selfplay", f":(exclude)kaggle/{DATASET_DIR}").stdout.strip()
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
    import think
    CTX = think.make_ctx(work=WORK, repo=REPO, start=START, budget_min=BUDGET_MIN, commit=COMMIT, n_gpus=N_GPUS,
                         vllm_ok=VLLM_OK, torch_ok=TORCH_OK, versions=VERSIONS)
    log(f"imported think; GPUs {CTX.gpus}; data {CTX.data_dir}; arms {[a['arm'] for a in CTX.arms]}")
except BaseException as e:
    log(f"unpack/import failed: {type(e).__name__}: {e}")
    traceback.print_exc()
'''

CELL_SETUP_STAGE = r'''# CELL 4: peft + accelerate (constrained so torch/transformers/vllm stay as vLLM left them); record versions
if CTX is not None:
    CTX.stage("1. setup: peft, versions", lambda: think.stage_setup(CTX), need_min=CTX.reserve_min + 10)
'''

CELL_SMOKE = r'''# CELL 5: smoke: both adapters train 10 steps on the longest games, are served, play 3 styles games each
if CTX is not None:
    CTX.stage("2. smoke", lambda: think.stage_smoke(CTX), need_min=CTX.reserve_min + 60)
'''

CELL_TRAIN = r'''# CELL 6: train `think` (GPU 0, reasoning kept) and `nodeal` (GPU 1, run 1's recipe) at once, wall-clock limited
if CTX is not None:
    CTX.stage("3. train think and nodeal", lambda: think.stage_train(CTX),
              need_min=CTX.reserve_min + CTX.eval_min_after_train + 20)
'''

CELL_SERVE = r'''# CELL 7: one vllm server per GPU with the base model and the adapters think, nodeal
if CTX is not None:
    CTX.stage("4. serve", lambda: think.stage_serve(CTX), need_min=CTX.reserve_min + 15)
'''

CELL_EVAL = r'''# CELL 8: think and nodeal on styles seeds 0..299, then one-deal 0..99 if time remains
if CTX is not None:
    CTX.stage("5. evaluate", lambda: think.stage_eval(CTX), need_min=CTX.reserve_min + 10)
'''

CELL_REPORT = r'''# CELL 9: merge shards, one report per arm and environment, results table with the pair
if CTX is not None:
    CTX.stage("6. reports", lambda: think.stage_reports(CTX))
'''

CELL_FINAL = r'''# CELL 10: always: stop servers and training, copy logs, zip the two final adapters, write summary.json
try:
    if CTX is not None:
        think.finalize(CTX)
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

MD_INTRO = """# one-deal run 3: does the teacher's reasoning, or more no-deal games, fix the losing deals?

Generated by `kaggle/build_think.py` (commit `__COMMIT__`); do not edit by hand.

The Qwen3-1.7B student trained on teacher games with the reasoning removed (run 1, adapter `s0`) copies the
teacher's moves but not its judgment in scenarios where no deal beats walking away. Two fixes, each one change
away from `s0`, trained from the base model with run 1's LoRA settings: `think` (the same 453 games with the
teacher's reasoning kept as a think block, trained and served with it) and `nodeal` (run 1's recipe on the
same games plus every other usable teacher game of a no-deal scenario). They train in parallel (GPU 0 and 1),
then play styles seeds 0..299 and one-deal seeds 0..99.

Outputs: `summary.json`, `runs/<env>/<arm>/`, `adapter_think.zip`, `adapter_nodeal.zip`, `logs/`,
`smoke_result.json`. Stages: setup, smoke (a failure stops the run), train, serve, evaluate, reports, finalize.
"""


def build_notebook(root: Path = ROOT, out_dir: Path = None, data_dir: str = "training/data/v2") -> tuple:
    out_dir = Path(out_dir) if out_dir else root / "kaggle" / OUT_NAME
    commit, when = git_stamp(root)
    payload = make_payload(root, data_dir)
    write_dataset(root, data_dir, out_dir.parent / DATASET_DIR)
    sub = lambda s: s.replace("__COMMIT__", commit).replace("__COMMIT_DATE__", when)
    setup = first.CELL_SETUP
    for old, new in (("BUDGET_MIN = 110", f"BUDGET_MIN = {BUDGET_MIN}"),
                     ("one-deal first run", "one-deal think")):
        if old not in setup:
            raise RuntimeError(f"kaggle/build.py CELL_SETUP changed: {old!r} not found")
        setup = setup.replace(old, new)
    cells = [first._cell(sub(MD_INTRO), "markdown"), first._cell(sub(setup)), first._cell(first.CELL_INSTALL),
             first._cell(CELL_UNPACK.replace("__PAYLOAD__", payload)), first._cell(CELL_SETUP_STAGE),
             first._cell(CELL_SMOKE), first._cell(CELL_TRAIN), first._cell(CELL_SERVE), first._cell(CELL_EVAL),
             first._cell(CELL_REPORT), first._cell(CELL_FINAL)]
    nb = {"cells": cells, "nbformat": 4, "nbformat_minor": 5,
          "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
                       "language_info": {"name": "python"},
                       "kaggle": {"accelerator": "nvidiaTeslaT4", "isGpuEnabled": True,
                                  "isInternetEnabled": True, "language": "python", "sourceType": "notebook"}}}
    meta = {"id": KERNEL_ID, "title": KERNEL_TITLE, "code_file": f"{OUT_NAME}.ipynb", "language": "python",
            "kernel_type": "notebook", "is_private": True, "enable_gpu": True, "enable_internet": True,
            "machine_shape": "NvidiaTeslaT4", "dataset_sources": [DATASET_ID], "competition_sources": [],
            "kernel_sources": list(KERNEL_SOURCES), "model_sources": []}
    out_dir.mkdir(parents=True, exist_ok=True)
    nb_path, meta_path = out_dir / f"{OUT_NAME}.ipynb", out_dir / "kernel-metadata.json"
    nb_path.write_text(json.dumps(nb, indent=1) + "\n")
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")
    return nb_path, meta_path, commit


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default="training/data/v2", help="folder (under the repo) with think.jsonl etc.")
    a = ap.parse_args(argv)
    nb, meta, commit = build_notebook(data_dir=a.data_dir)
    ds = nb.parent.parent / DATASET_DIR
    size = sum(f.stat().st_size for f in ds.iterdir())
    print(f"wrote {nb.relative_to(ROOT)} ({nb.stat().st_size:,} bytes) and {meta.relative_to(ROOT)}; commit {commit}")
    print(f"wrote {ds.relative_to(ROOT)}/ ({size:,} bytes) for the private dataset {DATASET_ID}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
