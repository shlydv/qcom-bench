"""Ensure the repo's `src/` is importable when running inside `hub/qcom_bench/`."""

from pathlib import Path
import sys


def ensure_core() -> None:
    try:
        import one_deal  # noqa: F401
        return
    except ImportError:
        pass
    # hub/qcom_bench/src/qcom_bench/_core.py -> repo root is parents[4]
    here = Path(__file__).resolve()
    repo_src = here.parents[4] / "src" if len(here.parents) > 4 else None
    if repo_src is not None and (repo_src / "one_deal" / "__init__.py").is_file() and str(repo_src) not in sys.path:
        sys.path.insert(0, str(repo_src))
