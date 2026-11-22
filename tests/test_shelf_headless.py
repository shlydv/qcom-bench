"""scripts/run_claude_headless.py with --env shelf, against the fake `claude` (tests/fake_claude.py)
playing a scripted shelf player over real MCP stdio. No real claude, no network."""

import importlib.util
import json
import stat
import sys
from pathlib import Path

import pytest

pytest.importorskip("mcp")

from one_deal import cli  # noqa: E402
from one_deal.runs import load_records, report  # noqa: E402
from one_deal.shelf.baselines import SHELF_BASELINES  # noqa: E402
from one_deal.shelf.env import ShelfEpisode  # noqa: E402
from one_deal.shelf.tools import TOOL_SPECS  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FAKE = ROOT / "tests" / "fake_claude.py"
MODEL = "claude-haiku-5-5"
SHELF_TOOLS = [t["function"]["name"] for t in TOOL_SPECS]

_spec = importlib.util.spec_from_file_location("run_claude_headless_shelf", ROOT / "scripts" / "run_claude_headless.py")
drv = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(drv)


@pytest.fixture
def env(tmp_path, monkeypatch):
    claude = tmp_path / "bin" / "claude"
    claude.parent.mkdir()
    claude.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "$@"\n')
    claude.chmod(claude.stat().st_mode | stat.S_IXUSR)
    cfg = tmp_path / "claude-config"
    cfg.mkdir()
    dump = tmp_path / "dump"
    monkeypatch.setenv("FAKE_CLAUDE_DUMP", str(dump))
    monkeypatch.delenv("FAKE_CLAUDE_MODE", raising=False)
    monkeypatch.delenv("FAKE_CLAUDE_POLICY", raising=False)
    return {"claude": str(claude), "cfg": cfg, "dump": dump, "out": tmp_path / "run", "mp": monkeypatch}


def run(env, *extra, n=2, seed=0, workers=2, shelf=True):
    argv = ["--model", MODEL, "--n", str(n), "--seed", str(seed), "--out", str(env["out"]),
            "--config-dir", str(env["cfg"]), "--claude-bin", env["claude"], "--workers", str(workers),
            "--server-python", sys.executable, *(["--env", "shelf"] if shelf else []), *extra]
    return drv.main(argv)


def recs(env):
    return {r["seed"]: r for r in load_records(env["out"])}


def test_shelf_run_scores_equal_the_scripted_player(env, capsys):
    assert run(env, n=3) == 0
    r = recs(env)
    assert sorted(r) == [0, 1, 2]
    for sd, rec in r.items():
        ref = SHELF_BASELINES["explore_narrow"](ShelfEpisode(sd)).result()
        assert rec["status"] == "done", rec.get("error")
        assert rec["env"] == "shelf" and rec["score"] == ref["score"] and rec["profit"] == ref["profit"]
        assert rec["messages_used"] == ref["messages_used"] and rec["slots_filled"] == ref["slots_filled"]
        assert rec["outcome"] == ref["end_reason"] and rec["replay_consistent"] is True
        assert rec["gate"]["clean"] is True and rec["tool_calls"]["get_shelf"] == 1
        assert rec["text_only_turns"] == 0 and rec["shelf_closed"] is True
        assert "plan" in rec["scenario"]["hidden"]
    cfg = json.loads((env["out"] / "config.json").read_text())
    assert cfg["env"] == "shelf" and cfg["max_turns"] == 150 and cfg["episode_timeout"] == 3600
    assert len(cfg["harness_init"]["tools"]) == 8
    d = json.loads((env["dump"] / "seed_0.json").read_text())
    argv = d["argv"]
    assert argv[argv.index("--allowedTools") + 1] == "mcp__one_deal__*"
    assert argv[argv.index("--max-turns") + 1] == "150"
    assert "mcp__one_deal__evaluate_shelf" in d["system_prompt"] and "as if you had called finish" in d["system_prompt"]
    assert argv[1].startswith("All 10 brands have opened") and "mcp__one_deal__get_shelf" in argv[1]
    capsys.readouterr()
    assert cli.main(["report", str(env["out"])]) == 0
    text = capsys.readouterr().out
    assert "env: shelf" in text and "episodes: 3 seeds (3 scored, 0 errored" in text
    assert report(env["out"]).startswith("run:")


def test_agent_that_stops_early_is_scored_as_finish(env):
    env["mp"].setenv("FAKE_CLAUDE_MODE", "stop_early")
    env["mp"].setenv("FAKE_CLAUDE_POLICY", "accept_list_best")
    assert run(env, n=2) == 0
    for sd, rec in recs(env).items():
        assert rec["status"] == "abandoned" and rec["abandon_reason"] == "agent_stopped"
        assert rec["outcome"] == "abandoned" and rec["shelf_closed"] is False
        # one message (an accept) went through before the stop: it counts
        ep = ShelfEpisode(sd)
        first = SHELF_BASELINES["accept_list_best"](ShelfEpisode(sd)).assortment()[0]
        ep.step_action(first, {"action": "accept"})
        assert rec["score"] == ep.finish()["score"] and rec["slots_filled"] == 1


def test_max_turns_and_timeout_are_scored_as_finish(env):
    env["mp"].setenv("FAKE_CLAUDE_MODE", "max_turns")
    assert run(env, n=1) == 0
    r = recs(env)[0]
    assert r["status"] == "abandoned" and r["abandon_reason"] == "max_turns" and r["score"] is not None


def test_one_deal_agent_or_tool_list_fails_the_shelf_gate():
    ok = {"model": MODEL, "tools": [f"mcp__one_deal__{t}" for t in SHELF_TOOLS], "plugins": [],
          "mcp_servers": [{"name": "one_deal", "status": "connected"}], "apiKeySource": "none",
          "skills": [], "slash_commands": []}
    assert drv.check_init(ok, MODEL, drv.env_tool_names("shelf"))["clean"]
    g = drv.check_init(ok, MODEL)  # one-deal's tool names expected
    assert not g["clean"] and any("extra tool" in p for p in g["problems"])
    od = {**ok, "tools": [f"mcp__one_deal__{t}" for t in drv.TOOL_NAMES]}
    g = drv.check_init(od, MODEL, drv.env_tool_names("shelf"))
    assert not g["clean"] and any("game tools missing" in p for p in g["problems"])


def test_dry_run_in_shelf_mode(env, capsys):
    assert run(env, "--dry-run", n=1) == 0
    out = capsys.readouterr().out
    assert '"ONE_DEAL_ENV": "shelf"' in out and '"ONE_DEAL_SEED": "0"' in out
    assert "env: shelf" in out and "max turns: 150" in out and "episode timeout: 3600s" in out
    assert "--max-turns 150" in out and "mcp__one_deal__propose_terms" in out
    assert "All 10 brands have opened" in out
    assert not env["out"].exists()
    assert run(env, "--dry-run", n=1, shelf=False) == 0
    out = capsys.readouterr().out
    assert "ONE_DEAL_ENV" not in out and "--max-turns 30" in out and "env: one-deal" in out


def test_resume_with_another_env_refuses(env, capsys):
    assert run(env, n=1) == 0
    capsys.readouterr()
    assert run(env, n=2, shelf=False) == 2
    out = capsys.readouterr().out
    assert "refusing to run" in out and "--env" in out
    assert len(load_records(env["out"])) == 1
