"""Build self-contained Kaggle kernels.

    python kaggle/build.py first-run

writes kaggle/01_first_run/01_first_run.ipynb and kaggle/01_first_run/kernel-metadata.json.
The notebook embeds src/one_deal/*.py, kaggle/qwen_client.py, kaggle/first_run.py and the
Qwen3 tokenizer-config fixture as a base64 tar.gz (relative paths, no owner names, fixed
mtimes, so a rebuild of the same tree gives the same bytes) and stamps the git commit
(`+dirty` if the tree, ignoring the build output folder, has uncommitted changes).
Pushing, status and output download are done with the Kaggle CLI by the repo owner.
"""

from __future__ import annotations

import base64
import gzip
import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_NAME = "01_first_run"
KERNEL_ID = "shlydv/one-deal-first-run"
KERNEL_TITLE = "one-deal-first-run"


def payload_files(root: Path = ROOT) -> list:
    files = sorted((root / "src" / "one_deal").glob("*.py"))
    files += [root / "kaggle" / "qwen_client.py", root / "kaggle" / "first_run.py",
              root / "kaggle" / "fixtures" / "qwen3_4b_tokenizer_config.json"]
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
    gz = gzip.compress(buf.getvalue(), compresslevel=9, mtime=0)
    return base64.b64encode(gz).decode("ascii")


def git_stamp(root: Path = ROOT) -> tuple:
    def git(*args):
        return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=30)
    try:
        head = git("rev-parse", "--short=12", "HEAD")
        if head.returncode != 0:
            return "unknown", "unknown"
        commit = head.stdout.strip()
        when = git("log", "-1", "--format=%cI").stdout.strip()
        dirty = git("status", "--porcelain", "--", ".", f":(exclude)kaggle/{OUT_NAME}").stdout.strip()
        return commit + ("+dirty" if dirty else ""), when
    except (OSError, subprocess.SubprocessError):
        return "unknown", "unknown"


# ---------------------------------------------------------------- notebook cells

CELL_SETUP = r'''# CELL 1: commit stamp, clock, budget, GPUs
COMMIT = "__COMMIT__"
COMMIT_DATE = "__COMMIT_DATE__"
import importlib.metadata as md
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path

START = time.time()
BUDGET_MIN = 110          # every later stage checks the time left against this
WORK = Path(os.environ.get("ONE_DEAL_WORK", "/kaggle/working"))
WORK.mkdir(parents=True, exist_ok=True)
CTX = None                # set in cell 3
VLLM_OK = False           # set in cell 2
TORCH_OK = False          # set in cell 2


def log(*a):
    print(*a, flush=True)


def minutes_left():
    return BUDGET_MIN - (time.time() - START) / 60


def pkg_version(name):
    try:
        return md.version(name)
    except md.PackageNotFoundError:
        return None


log(f"one-deal first run   commit {COMMIT} ({COMMIT_DATE})   budget {BUDGET_MIN} min   work dir {WORK}")
try:
    r = subprocess.run(["nvidia-smi"], capture_output=True, text=True, timeout=60)
    log(r.stdout or r.stderr)
    r = subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True, timeout=60)
    N_GPUS = sum(1 for line in r.stdout.splitlines() if line.startswith("GPU "))
except Exception as e:
    log(f"nvidia-smi failed: {type(e).__name__}: {e}")
    N_GPUS = 0
# versions read from package metadata, NOT by importing torch: the vLLM install may replace it
VERSIONS = {"torch_before": pkg_version("torch"), "transformers_before": pkg_version("transformers"),
            "python": sys.version.split()[0]}
log(f"GPU count: {N_GPUS}   torch before install: {VERSIONS['torch_before']}   "
    f"transformers before install: {VERSIONS['transformers_before']}")
'''

CELL_INSTALL = r'''# CELL 2: pip install vllm (fallback to transformers if it fails); check torch afterwards
INSTALL_LOG = WORK / "logs" / "pip_install_vllm.log"
INSTALL_LOG.parent.mkdir(parents=True, exist_ok=True)
VERSION_PROBE = ("import importlib.metadata as md, json\n"
                 "def v(n):\n"
                 "    try: return md.version(n)\n"
                 "    except md.PackageNotFoundError: return None\n"
                 "print(json.dumps({n: v(n) for n in ('vllm', 'torch', 'transformers')}))")
TORCH_PROBE = ("import json, torch\n"
               "print(json.dumps({'torch': torch.__version__, 'cuda': torch.cuda.is_available(), "
               "'devices': torch.cuda.device_count(), 'cuda_build': torch.version.cuda}))")


def probe(code, timeout=600):
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout.strip(), p.stderr.strip()


try:
    if minutes_left() < 40:
        log(f"SKIPPED vLLM install: {minutes_left():.1f} min left")
    else:
        t0 = time.time()
        try:
            p = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "vllm"],
                               capture_output=True, text=True, timeout=30 * 60)
            rc, out = p.returncode, (p.stdout or "") + (p.stderr or "")
        except subprocess.TimeoutExpired as e:
            rc, out = -1, f"pip install timed out after 30 min\n{e.stdout or ''}{e.stderr or ''}"
        INSTALL_LOG.write_text(out if isinstance(out, str) else str(out))
        log(f"pip install vllm: exit {rc} after {(time.time() - t0) / 60:.1f} min; log tail:")
        log("\n".join(str(out).splitlines()[-30:]) or "(no output)")
        rc_v, out_v, err_v = probe(VERSION_PROBE)
        if rc_v == 0:
            VERSIONS.update(json.loads(out_v))
        log(f"installed versions: vllm {VERSIONS.get('vllm')}, torch {VERSIONS.get('torch')}, "
            f"transformers {VERSIONS.get('transformers')}")
        if VERSIONS.get("torch") != VERSIONS["torch_before"]:
            log(f"NOTE: the install replaced torch {VERSIONS['torch_before']} -> {VERSIONS.get('torch')}")
        if rc != 0:
            log("vLLM INSTALL FAILED: full log below; every model will use the transformers fallback")
            log(str(out)[-20000:])
        else:
            try:
                rc_i, _o, err_i = probe("import vllm; print(vllm.__version__)", timeout=900)
            except subprocess.TimeoutExpired:
                rc_i, err_i = -1, "`import vllm` timed out after 15 min"
            VLLM_OK = rc_i == 0
            if not VLLM_OK:
                log(f"vLLM installed but `import vllm` fails; transformers fallback:\n{err_i[-4000:]}")
except BaseException as e:
    log(f"install step failed: {type(e).__name__}: {e}")
    traceback.print_exc()
try:
    rc_t, out_t, err_t = probe(TORCH_PROBE)
    if rc_t == 0:
        info = json.loads(out_t)
        TORCH_OK = bool(info["cuda"]) and info["devices"] >= 1
        log(f"torch check: {info}")
        if not TORCH_OK:
            log("TORCH BROKEN: torch imports but CUDA is not usable. The transformers fallback is off.")
    else:
        log(f"TORCH BROKEN: `import torch` fails after the install. The transformers fallback is off.\n"
            f"{err_t[-4000:]}")
except BaseException as e:
    log(f"torch check failed: {type(e).__name__}: {e}")
    traceback.print_exc()
log(f"VLLM_OK={VLLM_OK}  TORCH_OK={TORCH_OK}  {minutes_left():.1f} min left")
'''

CELL_UNPACK = r'''# CELL 3: unpack the embedded code (one_deal package, qwen_client, first_run) and import it
PAYLOAD = "__PAYLOAD__"
import base64
import io
import tarfile

REPO = WORK / "repo"
try:
    if REPO.exists():
        shutil.rmtree(REPO)
    REPO.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(base64.b64decode(PAYLOAD)), mode="r:gz") as tf:
        names = tf.getnames()
        if any(n.startswith("/") or ".." in n.split("/") for n in names):
            raise RuntimeError(f"unsafe path in payload: {names}")
        if hasattr(tarfile, "data_filter"):
            tf.extractall(REPO, filter="data")
        else:
            tf.extractall(REPO)
    log(f"unpacked {len(names)} files to {REPO}: {names}")
    sys.path[:0] = [str(REPO / "src"), str(REPO / "kaggle")]
    import one_deal
    import qwen_client
    import first_run
    CTX = first_run.Ctx(work=WORK, start=START, budget_min=BUDGET_MIN, commit=COMMIT, n_gpus=N_GPUS,
                        vllm_ok=VLLM_OK, torch_ok=TORCH_OK, versions=VERSIONS,
                        fixture=str(REPO / "kaggle" / "fixtures" / "qwen3_4b_tokenizer_config.json"))
    log(f"imported one_deal, qwen_client, first_run; models {[m['model'] for m in CTX.models]}; "
        f"{'one GPU: models run one after the other' if CTX.sequential else 'one GPU per model'}")
except BaseException as e:
    log(f"unpack/import failed: {type(e).__name__}: {e}")
    traceback.print_exc()
'''

CELL_BACKENDS = r'''# CELL 4: one vLLM server per model (4B on GPU 0 :8000, 1.7B on GPU 1 :8001), else transformers
if CTX is not None:
    CTX.stage("4. start backends", lambda: first_run.stage_backends(CTX), need_min=CTX.reserve_min + 5)
'''

CELL_SMOKE = r'''# CELL 5: smoke test per model: seeds 0, 1, 2 with 3 workers; one full transcript each
if CTX is not None:
    CTX.stage("5. smoke test", lambda: first_run.stage_smoke(CTX), need_min=CTX.reserve_min + 3)
'''

CELL_FULL = r'''# CELL 6: full run: seeds 0..99, 16 workers, both models at once (one thread each)
if CTX is not None:
    CTX.stage("6. full run", lambda: first_run.stage_full(CTX), need_min=CTX.reserve_min + 2)
'''

CELL_REPORT = r'''# CELL 7: report per run (also written to <run_dir>/report.txt) and generation throughput
if CTX is not None:
    CTX.stage("7. reports", lambda: first_run.stage_reports(CTX))
'''

CELL_SEQUENTIAL = r'''# CELL 8: only with one GPU: free it and play the remaining model(s) the same way
if CTX is not None and CTX.sequential:
    CTX.stage("release GPU", lambda: first_run.release_active(CTX))
    CTX.stage("remaining models (one GPU)", lambda: first_run.run_remaining_sequential(CTX))
else:
    log("two GPUs (or no context): nothing to do here")
'''

CELL_FINAL = r'''# CELL 9: always: stop servers, copy vLLM logs, write summary.json, print total minutes
try:
    if CTX is not None:
        first_run.finalize(CTX)
    else:
        (WORK / "summary.json").write_text(json.dumps(
            {"commit": COMMIT, "versions": VERSIONS, "vllm_install_ok": VLLM_OK, "torch_ok": TORCH_OK,
             "error": "payload not unpacked or not imported; nothing ran", "models": {}}, indent=2) + "\n")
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

MD_INTRO = """# one-deal: first run of Qwen3-4B and Qwen3-1.7B

Generated by `kaggle/build.py first-run` (commit `__COMMIT__`); do not edit by hand.
Each model plays seeds 0..99 of the one-deal negotiation through tool calls, served by vLLM
(raw `/v1/completions`, prompt rendered from the model's own chat template, tool calls parsed
in `qwen_client.py`), with a transformers fallback. Outputs: `runs/<model>/episodes.jsonl`,
`runs/<model>/report.txt`, `runs/smoke/`, `logs/`, `summary.json`.
"""


def _cell(src: str, kind: str = "code") -> dict:
    lines = src.splitlines(keepends=True)
    c = {"cell_type": kind, "metadata": {}, "source": lines}
    if kind == "code":
        c.update({"execution_count": None, "outputs": []})
    return c


def build_first_run(root: Path = ROOT, out_dir: Path = None) -> tuple:
    out_dir = Path(out_dir) if out_dir else root / "kaggle" / OUT_NAME
    commit, when = git_stamp(root)
    payload = make_payload(root)
    sub = lambda s: s.replace("__COMMIT__", commit).replace("__COMMIT_DATE__", when)
    cells = [_cell(sub(MD_INTRO), "markdown"), _cell(sub(CELL_SETUP)), _cell(CELL_INSTALL),
             _cell(CELL_UNPACK.replace("__PAYLOAD__", payload)), _cell(CELL_BACKENDS), _cell(CELL_SMOKE),
             _cell(CELL_FULL), _cell(CELL_REPORT), _cell(CELL_SEQUENTIAL), _cell(CELL_FINAL)]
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
    nb_path = out_dir / f"{OUT_NAME}.ipynb"
    meta_path = out_dir / "kernel-metadata.json"
    nb_path.write_text(json.dumps(nb, indent=1) + "\n")
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")
    return nb_path, meta_path, commit


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv != ["first-run"]:
        print("usage: python kaggle/build.py first-run", file=sys.stderr)
        return 2
    nb, meta, commit = build_first_run()
    print(f"wrote {nb.relative_to(ROOT)} ({nb.stat().st_size:,} bytes) and {meta.relative_to(ROOT)}; "
          f"commit {commit}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
