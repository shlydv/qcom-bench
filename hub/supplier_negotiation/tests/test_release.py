"""The release folder made by scripts/make_hub_release.py is self-contained and faithful."""

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tarfile
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
SCRIPT = REPO / "scripts" / "make_hub_release.py"

_spec = importlib.util.spec_from_file_location("make_hub_release", SCRIPT)
mhr = importlib.util.module_from_spec(_spec)
sys.modules["make_hub_release"] = mhr
_spec.loader.exec_module(mhr)


def force_include() -> dict:
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text())
    return cfg["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]


@pytest.fixture(scope="module")
def release(tmp_path_factory):
    out = tmp_path_factory.mktemp("rel")
    mhr.build_release(REPO, out)
    return out / "supplier_negotiation"


def test_files_are_the_force_include_set_and_byte_identical(release):
    dests = set(force_include().values())
    got = {p.relative_to(release).as_posix() for p in (release / "one_deal").rglob("*.py")}
    assert got == dests and len(dests) == 17
    for src_rel, dest in force_include().items():
        assert (release / dest).read_bytes() == (ROOT / src_rel).resolve().read_bytes(), dest
    src_files = sorted((ROOT / "src" / "supplier_negotiation").glob("*.py"))
    assert len(src_files) == 6
    for src in src_files:
        assert (release / "supplier_negotiation" / src.name).read_bytes() == src.read_bytes()
    tests = {p.name for p in (release / "tests").glob("*.py")}
    assert tests == {p.name for p in (ROOT / "tests").glob("*.py")} - mhr.EXCLUDED_TESTS


def test_manifest_and_pyproject(release):
    manifest = json.loads((release / "RELEASE.json").read_text())
    assert isinstance(manifest["source_dirty"], bool) and len(manifest["source_commit"]) == 40
    paths = [f["path"] for f in manifest["files"]]
    assert paths == sorted(paths) and "RELEASE.json" not in paths
    on_disk = {p.relative_to(release).as_posix() for p in release.rglob("*")
               if p.is_file() and p.name != "RELEASE.json"}
    assert set(paths) == on_disk
    for f in manifest["files"]:
        assert hashlib.sha256((release / f["path"]).read_bytes()).hexdigest() == f["sha256"]
        assert (REPO / f["source"]).is_file()
    cfg = tomllib.loads((release / "pyproject.toml").read_text())
    wheel = cfg["tool"]["hatch"]["build"]["targets"]["wheel"]
    assert "force-include" not in wheel
    assert wheel["packages"] == ["supplier_negotiation", "one_deal"]
    hub = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert cfg["project"] == hub["project"] and cfg["build-system"] == hub["build-system"]


def test_imports_resolve_inside_the_release(release, tmp_path):
    code = ("import supplier_negotiation, supplier_negotiation.toolset, supplier_negotiation.gold, one_deal\n"
            "print(supplier_negotiation.__file__); print(one_deal.__file__)")
    env = {"PYTHONPATH": str(release), "PYTHONDONTWRITEBYTECODE": "1", "PATH": "/usr/bin:/bin"}
    r = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    for line in r.stdout.split():
        assert Path(line).resolve().is_relative_to(release.resolve()), (
            f"{line} is outside the release; an editable install of supplier_negotiation may be "
            "taking precedence over PYTHONPATH")


def test_sdist_builds_and_is_complete(release, tmp_path):
    if importlib.util.find_spec("build") is None:
        pytest.skip("the 'build' module is not installed")
    dist = tmp_path / "dist"
    r = subprocess.run([sys.executable, "-m", "build", "--sdist", "--no-isolation", "--outdir", str(dist),
                        str(release)], cwd=tmp_path, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    (sdist,) = dist.glob("*.tar.gz")
    with tarfile.open(sdist) as tf:
        names = {n.split("/", 1)[1] for n in tf.getnames() if "/" in n}
    manifest = json.loads((release / "RELEASE.json").read_text())
    expected = {f["path"] for f in manifest["files"] if f["path"].startswith(("one_deal/", "supplier_negotiation/"))}
    expected |= {"README.md", "RELEASE.json", "pyproject.toml"}
    assert len(expected) >= 17 + 6 + 3
    assert expected <= names, sorted(expected - names)


def test_refusing_rules(tmp_path):
    for bad in ("src", "runs", "kaggle", "hub/supplier_negotiation"):
        with pytest.raises(mhr.ReleaseError):
            mhr.build_release(REPO, REPO / bad / "out_should_not_exist")
        assert not (REPO / bad / "out_should_not_exist").exists()
    out = tmp_path / "o"
    mhr.build_release(REPO, out)
    with pytest.raises(mhr.ReleaseError):
        mhr.build_release(REPO, out)
    mhr.build_release(REPO, out, force=True)  # a folder this tool made may be replaced
    foreign = tmp_path / "f" / "supplier_negotiation"
    foreign.mkdir(parents=True)
    (foreign / "keep.txt").write_text("mine")
    with pytest.raises(mhr.ReleaseError):
        mhr.build_release(REPO, tmp_path / "f", force=True)
    assert (foreign / "keep.txt").read_text() == "mine"


def test_config_table_matches_release_readme():
    def table(p):
        return [l for l in p.read_text().splitlines() if l.startswith("|")]
    a, b = table(ROOT / "README.md"), table(ROOT / "README.release.md")
    assert a and a == b
