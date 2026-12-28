"""Integration tests for QCom-Bench v2 CLI, MCP server, and suite evaluator."""

import json
import sys
from pathlib import Path

from one_deal import cli
from one_deal.suite import run_suite_eval


def test_cli_demand_and_warehouse_show(capsys):
    assert cli.main(["demand-show", "--seed", "0", "--agent"]) == 0
    out = capsys.readouterr().out
    assert "4-WAY SEARCH TELEMETRY" in out and "KICKOFF" in out

    assert cli.main(["warehouse-show", "--seed", "0", "--agent"]) == 0
    out2 = capsys.readouterr().out
    assert "FEFO aging" in out2 and "KICKOFF" in out2


def test_mcp_server_registers_demand_and_warehouse(tmp_path):
    mcp_dir = str(Path(__file__).resolve().parents[1] / "mcp_server")
    if mcp_dir not in sys.path:
        sys.path.insert(0, mcp_dir)
    import one_deal_mcp as m

    for env_name in ("demand", "warehouse"):
        gs = m.GameState(0, tmp_path / f"{env_name}.json", env=env_name)
        assert len(gs.specs) >= 8
        first_tool = gs.specs[0]["function"]["name"]
        res = gs.call(first_tool, {})
        assert "error" not in res
        assert (tmp_path / f"{env_name}.json").exists()


def test_suite_eval_mini_smoke(tmp_path):
    out_p = tmp_path / "bench.json"
    res = run_suite_eval(
        n_one_deal=5, n_styles=10, n_shelf=5, n_season=4, n_demand=6, n_warehouse=6, n_continual=4,
        seed_start=10000, workers=2, out_path=out_p,
    )
    assert out_p.exists()
    loaded = json.loads(out_p.read_text())
    assert loaded["version"] == "2.0"
    assert set(loaded["envs"].keys()) == {"one-deal", "styles", "shelf", "season", "demand", "warehouse"}
    assert "symbolic_world_model_composite" in loaded["composite"]
    assert set(loaded["traces"].keys()) == {"season", "demand", "warehouse"}
