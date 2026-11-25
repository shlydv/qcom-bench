"""The wheel's bundled core modules (pyproject force-include) cover what the package imports."""

import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO_SRC = ROOT.parents[1] / "src"


def test_force_include_covers_the_import_closure():
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text())
    included = cfg["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    # every source path exists in the repo and maps to the same relative path in the wheel
    for src, dest in included.items():
        assert (ROOT / src).is_file(), src
        assert dest == "one_deal/" + src.split("src/one_deal/", 1)[1]
    code = (
        "import sys, supplier_negotiation, supplier_negotiation.toolset, supplier_negotiation.gold\n"
        "import one_deal.agent, one_deal.baselines, one_deal.styles.baselines, one_deal.styles.env\n"
        "print('\\n'.join(sorted(m.__file__ for n, m in sys.modules.items() "
        "if n.startswith('one_deal') and getattr(m, '__file__', None))))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                         env={"PYTHONPATH": f"{ROOT / 'src'}:{REPO_SRC}", "PYTHONDONTWRITEBYTECODE": "1",
                              "PATH": "/usr/bin"}).stdout.split()
    needed = {"one_deal/" + p.split("src/one_deal/", 1)[1] for p in out}
    assert needed <= set(included.values()), sorted(needed - set(included.values()))
    # and nothing is bundled that is not imported (cli, runs, shelf and season stay out)
    assert set(included.values()) <= needed, sorted(set(included.values()) - needed)
