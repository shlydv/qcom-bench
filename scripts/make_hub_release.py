"""Turn hub/supplier_negotiation into a self-contained, buildable folder.

    python scripts/make_hub_release.py --out DIR [--force]

writes DIR/supplier_negotiation/ (flat layout: pyproject.toml, README.md, RELEASE.json,
supplier_negotiation/, one_deal/, tests/). The one_deal files are read from the hub pyproject's
`force-include` table, so that table stays the single source of truth. Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

HUB_REL = "hub/supplier_negotiation"
EXCLUDED_TESTS = {"test_core_wheel.py", "test_release.py"}
FORBIDDEN_OUT = ("src", "runs", "kaggle", HUB_REL)


class ReleaseError(RuntimeError):
    """The release cannot be built or written safely."""


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _is_within(path: Path, parent: Path) -> bool:
    return path == parent or parent in path.parents


def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)  # JSON strings are valid TOML basic strings
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{json.dumps(k)} = {_toml_value(x)}" for k, x in v.items()) + " }"
    raise TypeError(f"cannot write {type(v).__name__} to TOML")


def _toml_table(name: str, table: dict) -> str:
    lines = [f"[{name}]"] + [f"{k} = {_toml_value(v)}" for k, v in table.items()]
    return "\n".join(lines) + "\n"


def render_pyproject(hub_cfg: dict) -> str:
    """Release pyproject text; [project] and [build-system] are copied from the hub file."""
    parts = [
        _toml_table("project", hub_cfg["project"]),
        _toml_table("build-system", hub_cfg["build-system"]),
        '[tool.hatch.build.targets.wheel]\npackages = ["supplier_negotiation", "one_deal"]\n',
        '[tool.pytest.ini_options]\ntestpaths = ["tests"]\npythonpath = ["."]\n'
        'asyncio_mode = "auto"\nasyncio_default_fixture_loop_scope = "function"\n',
    ]
    return "\n".join(parts)


def _git(repo_root: Path, *args: str) -> str:
    r = subprocess.run(["git", *args], cwd=repo_root, capture_output=True, text=True)
    if r.returncode != 0:
        raise ReleaseError(f"git {' '.join(args)} failed: {r.stderr.strip()}")
    return r.stdout


def _check_out(repo_root: Path, out_dir: Path, force: bool) -> Path:
    repo_root = repo_root.resolve()
    out = Path(out_dir).resolve()
    for rel in FORBIDDEN_OUT:
        if _is_within(out, repo_root / rel):
            raise ReleaseError(f"refusing --out inside {rel}/: {out}")
    target = out / "supplier_negotiation"
    if target.exists() or target.is_symlink():
        if not force:
            raise ReleaseError(f"{target} exists; pass --force to replace a previous release")
        if target.is_symlink() or not target.is_dir() or not (target / "RELEASE.json").is_file():
            raise ReleaseError(f"{target} has no RELEASE.json, so it was not made by this tool; "
                               "not deleting it")
        shutil.rmtree(target)
    return target


def build_release(repo_root, out_dir, force: bool = False) -> list[Path]:
    """Write the release folder; returns the files written (absolute paths), RELEASE.json last."""
    repo_root = Path(repo_root).resolve()
    hub = repo_root / HUB_REL
    hub_pyproject = hub / "pyproject.toml"
    hub_cfg = tomllib.loads(hub_pyproject.read_text())
    force_include = hub_cfg["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]

    # plan every (source, destination) pair before touching the disk
    plan: list[tuple[Path, str]] = []  # (source file, path inside the release)
    for src_rel, dest in force_include.items():
        src = (hub / src_rel).resolve()
        if not src.is_file():
            raise ReleaseError(f"force-include source missing: {src_rel}")
        if not _is_within(src, repo_root / "src" / "one_deal") or not dest.startswith("one_deal/"):
            raise ReleaseError(f"unexpected force-include entry: {src_rel} -> {dest}")
        plan.append((src, dest))
    for src in sorted((hub / "src" / "supplier_negotiation").glob("*.py")):
        plan.append((src, f"supplier_negotiation/{src.name}"))
    for src in sorted((hub / "tests").glob("*.py")):
        if src.name not in EXCLUDED_TESTS:
            plan.append((src, f"tests/{src.name}"))
    plan.append((hub / "README.release.md", "README.md"))

    target = _check_out(repo_root, Path(out_dir), force)
    target.mkdir(parents=True)

    entries = []
    for src, dest in plan:
        dst = target / dest
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        entries.append({"path": dest, "source": src.relative_to(repo_root).as_posix(),
                        "sha256": _sha256(dst)})

    pyproject = target / "pyproject.toml"
    pyproject.write_text(render_pyproject(hub_cfg))
    new_cfg = tomllib.loads(pyproject.read_text())
    assert new_cfg["project"] == hub_cfg["project"], "[project] differs from the hub pyproject"
    assert new_cfg["build-system"] == hub_cfg["build-system"], "[build-system] differs from the hub"
    entries.append({"path": "pyproject.toml", "source": f"{HUB_REL}/pyproject.toml",
                    "sha256": _sha256(pyproject)})

    dirty = _git(repo_root, "status", "--porcelain", "--", "src/one_deal", HUB_REL).strip()
    manifest = {
        "source_commit": _git(repo_root, "rev-parse", "HEAD").strip(),
        "source_dirty": bool(dirty),
        "files": sorted(entries, key=lambda e: e["path"]),
    }
    release_json = target / "RELEASE.json"
    release_json.write_text(json.dumps(manifest, indent=2) + "\n")
    return [target / e["path"] for e in manifest["files"]] + [release_json]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", required=True, type=Path, help="parent folder; writes OUT/supplier_negotiation/")
    ap.add_argument("--force", action="store_true", help="replace a previous release made by this tool")
    args = ap.parse_args(argv)
    repo_root = Path(__file__).resolve().parents[1]
    try:
        written = build_release(repo_root, args.out, force=args.force)
    except ReleaseError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    base = (args.out.resolve() / "supplier_negotiation")
    for p in written:
        print(p.relative_to(base).as_posix())
    print(f"{len(written)} files written to {base}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
