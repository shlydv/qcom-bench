"""scripts/run_claude_headless.py with --env season, against the fake `claude` (tests/fake_claude.py)
playing a scripted season player over real MCP stdio. No real claude, no network. Also the transcript viewer."""

import importlib.util
import json
import stat
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("mcp")

from one_deal import cli  # noqa: E402
from one_deal.runs import load_records, report  # noqa: E402
from one_deal.season.env import SeasonEpisode  # noqa: E402
from one_deal.season.registry import all_players  # noqa: E402
from one_deal.season.tools import TOOL_SPECS, SeasonToolEpisode, complete_abandoned  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FAKE = ROOT / "tests" / "fake_claude.py"
MODEL = "claude-haiku-5-5"
SEASON_TOOLS = [t["function"]["name"] for t in TOOL_SPECS]

_spec = importlib.util.spec_from_file_location("run_claude_headless_season", ROOT / "scripts" / "run_claude_headless.py")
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


def run(env, *extra, n=2, seed=0, workers=2, season=True):
    argv = ["--model", MODEL, "--n", str(n), "--seed", str(seed), "--out", str(env["out"]),
            "--config-dir", str(env["cfg"]), "--claude-bin", env["claude"], "--workers", str(workers),
            "--server-python", sys.executable, *(["--env", "season"] if season else []), *extra]
    return drv.main(argv)


def recs(env):
    return {r["seed"]: r for r in load_records(env["out"])}


def test_season_run_scores_equal_the_scripted_player(env, capsys):
    assert run(env, n=2) == 0
    r = recs(env)
    assert sorted(r) == [0, 1]
    for sd, rec in r.items():
        ref = all_players()["squeezer"](SeasonEpisode(sd)).result()
        assert rec["status"] == "done", rec.get("error")
        assert rec["env"] == "season" and rec["score"] == ref["score"] and rec["profit"] == ref["profit"]
        assert rec["messages_used"] == ref["messages_used"] and rec["outcome"] == "done"
        assert rec["replay_consistent"] is True and rec["gate"]["clean"] is True
        assert rec["season_done"] is True and rec["text_only_turns"] == 0
        assert rec["tool_calls"]["get_season"] == 1 and rec["tool_calls"]["place_orders"] == 6
        assert "regime" in rec["scenario"]["hidden"] and len(rec["assortment"]) == 3
    cfg = json.loads((env["out"] / "config.json").read_text())
    assert cfg["env"] == "season" and cfg["max_turns"] == 300 and cfg["episode_timeout"] == 5400
    assert len(cfg["harness_init"]["tools"]) == 13
    d = json.loads((env["dump"] / "seed_0.json").read_text())
    argv = d["argv"]
    assert argv[argv.index("--allowedTools") + 1] == "mcp__one_deal__*"
    assert argv[argv.index("--max-turns") + 1] == "300"
    assert "mcp__one_deal__place_orders" in d["system_prompt"] and "played by default" in d["system_prompt"]
    assert argv[1].startswith("Review 1 is open") and "mcp__one_deal__get_season" in argv[1]
    capsys.readouterr()
    assert cli.main(["report", str(env["out"]), "--no-baselines"]) == 0
    text = capsys.readouterr().out
    assert "env: season" in text and "episodes: 2 seeds (2 scored, 0 errored" in text
    assert report(env["out"], with_baselines=False).startswith("run:")


def test_agent_that_stops_early_is_completed_by_the_default(env):
    env["mp"].setenv("FAKE_CLAUDE_MODE", "stop_early")
    assert run(env, n=1) == 0
    rec = recs(env)[0]
    assert rec["status"] == "abandoned" and rec["abandon_reason"] == "agent_stopped"
    assert rec["outcome"] == "abandoned" and rec["season_done"] is False
    # the first turn's calls went through (reads and the first message); then the default
    ref = SeasonToolEpisode(0)
    for c in rec["calls"]:
        if c["name"] not in ("get_season", "get_history", "get_searches", "get_offers"):
            from one_deal.season.tools import call_tool
            call_tool(ref, c["name"], c["arguments"])
    at = complete_abandoned(ref)
    assert rec["abandoned_at"] == at and rec["profit"] == ref.profit()


def test_max_turns_is_completed_by_the_default(env):
    env["mp"].setenv("FAKE_CLAUDE_MODE", "max_turns")
    assert run(env, n=1) == 0
    r = recs(env)[0]
    assert r["status"] == "abandoned" and r["abandon_reason"] == "max_turns" and r["score"] is not None


def test_other_env_tool_list_fails_the_season_gate():
    ok = {"model": MODEL, "tools": [f"mcp__one_deal__{t}" for t in SEASON_TOOLS], "plugins": [],
          "mcp_servers": [{"name": "one_deal", "status": "connected"}], "apiKeySource": "none",
          "skills": [], "slash_commands": []}
    assert drv.check_init(ok, MODEL, drv.env_tool_names("season"))["clean"]
    g = drv.check_init(ok, MODEL)
    assert not g["clean"] and any("extra tool" in p for p in g["problems"])
    g = drv.check_init({**ok, "tools": ok["tools"][:-1]}, MODEL, drv.env_tool_names("season"))
    assert not g["clean"] and any("game tools missing" in p for p in g["problems"])


def test_dry_run_in_season_mode(env, capsys):
    assert run(env, "--dry-run", n=1) == 0
    out = capsys.readouterr().out
    assert '"ONE_DEAL_ENV": "season"' in out and "env: season" in out
    assert "max turns: 300" in out and "episode timeout: 5400s" in out
    assert "mcp__one_deal__propose_terms" in out and "Review 1 is open" in out
    assert not env["out"].exists()


def test_resume_with_another_env_refuses(env, capsys):
    assert run(env, n=1) == 0
    capsys.readouterr()
    assert run(env, n=2, season=False) == 2
    assert "refusing to run" in capsys.readouterr().out and len(load_records(env["out"])) == 1


# ------------------------------------------------------------------ the transcript viewer

def test_transcript_viewer_on_headless_and_http_season_episodes(env, tmp_path):
    assert run(env, n=1) == 0
    viewer = ROOT / "scripts" / "show_transcript.py"
    p = subprocess.run([sys.executable, str(viewer), str(env["out"]), "--seed", "0"], capture_output=True,
                       text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    text = p.stdout
    for needle in ("# Seed 0", "season", "Hidden from the model", "hidden outcome", "## Review 1", "**Message 1 to",
                   "**Brand:**", "closes the review", "## Period 1 (orders)", "**orders:**", "period profit",
                   "## Review 2", "Renewal offers", "## Season over", "**Result:** profit", "Score ", "reference",
                   "cycle 1 assortment"):
        assert needle in text, needle
    # an HTTP-route record
    from one_deal.agent import ScriptedChatClient
    from one_deal.runs import run_many
    out = tmp_path / "http"
    run_many(lambda sd: ScriptedChatClient("relationship", sd, env="season"), [1], out, env="season",
             model_name="scripted:relationship", log=lambda *_: None)
    p = subprocess.run([sys.executable, str(viewer), str(out), "--seed", "1"], capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    assert "**Result:** profit" in p.stdout and "**Message 1 to" in p.stdout
    assert "## Season over" in p.stdout
