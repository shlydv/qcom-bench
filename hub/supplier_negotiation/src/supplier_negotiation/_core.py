"""Make the rules engine (`one_deal`) importable.

A built wheel carries it (see pyproject force-include). Run from a checkout of the repo
without installing the wheel, the engine is the repo's own `src/one_deal`; this puts that
directory on the path, but only when `one_deal` is not already importable and the directory
exists, so an installed wheel is never shadowed.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path


def ensure_core() -> None:
    if importlib.util.find_spec("one_deal") is not None:
        return
    # hub/supplier_negotiation/src/supplier_negotiation/_core.py -> the repo root is parents[4]
    here = Path(__file__).resolve()
    candidate = here.parents[4] / "src" if len(here.parents) > 4 else None
    if candidate is not None and (candidate / "one_deal" / "__init__.py").is_file():
        sys.path.append(str(candidate))
    if importlib.util.find_spec("one_deal") is None:
        raise ImportError(
            "supplier_negotiation needs the `one_deal` rules engine: install the wheel built "
            "from the repo (it bundles one_deal) or run from a checkout of the repo."
        )
