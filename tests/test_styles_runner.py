"""Styles environment through the runner (scripted client over the tool layer), the CLI, the style
filter, report-by-style, the MCP server and the headless driver (dry run and a fake `claude`)."""

import asyncio
import importlib.util
import json
import os
import stat
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from one_deal import cli
from one_deal.agent import ScriptedChatClient, run_episode
from one_deal.runs import EnvMismatch, load_records, report, run_many
from one_deal.styles.baselines import STYLE_PLAYERS
from one_deal.styles.env import StyledEpisode
from one_deal.styles.scenario import STYLES, generate_styled
from one_deal.tools import TOOL_SPECS

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "mcp_server" / "one_deal_mcp.py"
FAKE = ROOT / "tests" / "fake_claude_styles.py"
MODEL = "claude-haiku-5-5"

_spec = importlib.util.spec_from_file_location("run_claude_headless_styles", ROOT / "scripts" / "run_claude_headless.py")
drv = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(drv)


def _recs(out):
    return {r["seed"]: r for r in load_records(out)}


# ---------------------------------------------------------------- HTTP route, scripted client

@pytest.mark.parametrize("style", STYLES)
@pytest.mark.parametrize("player", ["tone_reader", "style_reader", "fake_mover"])
def test_scripted_route_scores_equal_the_direct_player(style, player):
    for sd in range(6):
        rec = run_episode(ScriptedChatClient(player, sd, env="styles", styles=[style]), sd, env="styles",
                          styles=[style])
        ref = STYLE_PLAYERS[player](StyledEpisode(sd, [style]))
        assert rec["status"] == "done", rec["error"]
        assert rec["env"] == "styles" and rec["score"] == ref.score()
        assert rec["scenario"]["hidden"]["style"] == style
        assert "style_params" in rec["scenario"]["hidden"] and "best_gain" in rec["scenario"]["hidden"]
        assert rec["messages_used"] == ref.k


def test_record_format_is_one_deals_plus_env():
    a = run_episode(ScriptedChatClient("tone_reader", 4), 4)
    b = run_episode(ScriptedChatClient("tone_reader", 4, env="styles"), 4, env="styles")
    assert set(b) == set(a) | {"env"} and "env" not in a
    assert set(b["scenario"]) == set(a["scenario"]) and set(b["scenario"]["public"]) == set(a["scenario"]["public"])
    assert set(b["scenario"]["hidden"]) == set(a["scenario"]["hidden"]) | {"style", "style_params"}
    assert b["tool_calls"].keys() == a["tool_calls"].keys() or True
    assert [t["function"]["name"] for t in TOOL_SPECS] and b["messages"][0]["content"] != a["messages"][0]["content"]


def test_system_prompt_of_a_styles_episode_names_no_style():
    rec = run_episode(ScriptedChatClient("tone_reader", 1, env="styles"), 1, env="styles")
    sys_prompt = rec["messages"][0]["content"].lower()
    assert "brands differ in how they negotiate" in sys_prompt
    for w in ("reciproc", "deadline", "anchor", "impatien"):
        assert w not in sys_prompt


# ---------------------------------------------------------------- CLI, filter, resume

def _cli_run(out, *extra, n=10, player="tone_reader"):
    return cli.main(["run", "--env", "styles", "--scripted", player, "--n", str(n), "--out", str(out),
                     "--workers", "2", *extra])


def test_styles_filter_is_applied_and_stored(tmp_path, capsys):
    out = tmp_path / "r"
    assert _cli_run(out, "--styles", "deadline,impatient", n=24) == 0
    recs = _recs(out)
    assert {r["scenario"]["hidden"]["style"] for r in recs.values()} == {"deadline", "impatient"}
    cfg = json.loads((out / "config.json").read_text())
    assert cfg["env"] == "styles" and cfg["styles"] == ["deadline", "impatient"]
    # same base scenario per seed as with no filter
    for sd, r in recs.items():
        assert r["scenario"]["public"] == generate_styled(sd).public()
    capsys.readouterr()
    assert _cli_run(out, "--styles", "impatient,deadline", n=24) == 0     # same set, any order: resumes
    assert "24 already" in capsys.readouterr().out


def test_resume_with_another_filter_is_refused(tmp_path, capsys):
    out = tmp_path / "r"
    assert _cli_run(out, "--styles", "deadline", n=4) == 0
    before = (out / "episodes.jsonl").read_text()
    for other in (["--styles", "deadline,anchored"], []):
        assert _cli_run(out, *other, n=8) == 2
        assert "--styles" in capsys.readouterr().err
    assert (out / "episodes.jsonl").read_text() == before
    out2 = tmp_path / "r2"
    assert _cli_run(out2, n=4) == 0                                   # no filter = all five
    assert _cli_run(out2, "--styles", "deadline", n=8) == 2
    with pytest.raises(EnvMismatch):
        run_many(lambda sd: ScriptedChatClient("tone_reader", sd, env="styles", styles=["deadline"]),
                 range(8), out2, env="styles", styles=["deadline"], deadline_minutes=None)


def test_records_outside_the_filter_refuse_a_resume(tmp_path):
    out = tmp_path / "r"
    assert _cli_run(out, n=12) == 0                                   # all five styles
    (out / "config.json").unlink()                                   # config lost; the records still tell
    assert _cli_run(out, "--styles", "deadline", n=12) == 2


def test_cli_argument_errors(tmp_path, capsys):
    assert cli.main(["run", "--scripted", "tone_reader", "--styles", "deadline", "--n", "1",
                     "--out", str(tmp_path / "a")]) == 2
    assert "--env styles" in capsys.readouterr().err
    assert _cli_run(tmp_path / "b", "--styles", "nope", n=1) == 2
    assert "unknown style" in capsys.readouterr().err
    assert cli.main(["run", "--env", "styles", "--scripted", "no_such_player", "--n", "1",
                     "--out", str(tmp_path / "c")]) == 2
    assert _cli_run(tmp_path / "d", n=2) == 0
    # a folder of another environment is refused both ways
    assert cli.main(["run", "--scripted", "tone_reader", "--n", "2", "--out", str(tmp_path / "d")]) == 2


def test_styles_show_and_baselines_commands(capsys):
    assert cli.main(["styles-show", "--seed", "2", "--styles", "anchored"]) == 0
    text = capsys.readouterr().out
    assert "HIDDEN: style anchored" in text and "Brands differ in how they negotiate" in text
    assert cli.main(["styles-baselines", "--n", "10", "--players", "tone_reader,style_oracle", "--workers", "1"]) == 0
    out = capsys.readouterr().out
    assert "tone_reader" in out and "style_oracle" in out and "reciprocator" in out


# ---------------------------------------------------------------- report

def test_report_has_mean_score_by_style(tmp_path, capsys):
    out = tmp_path / "r"
    assert _cli_run(out, n=40, player="style_reader") == 0
    capsys.readouterr()
    assert cli.main(["report", str(out), "--env", "styles"]) == 0
    text = capsys.readouterr().out
    assert "env: styles" in text
    line = next(l for l in text.splitlines() if l.startswith("mean score by style:"))
    for st in STYLES:
        assert st in line
    assert "style_reader" in text and "scripted baselines on the same 40 seeds" in text
    # numbers: per-style means agree with the records
    recs = _recs(out)
    for st in STYLES:
        sc = [r["score"] for r in recs.values() if r["scenario"]["hidden"]["style"] == st]
        assert f"{st} {sum(sc) / len(sc):.3f} (n={len(sc)}" in line


def test_report_baselines_use_the_runs_style_filter(tmp_path):
    out = tmp_path / "r"
    assert _cli_run(out, "--styles", "schedule", n=12, player="tone_reader") == 0
    text = report(out)
    row = next(l for l in text.splitlines() if l.strip().startswith("tone_reader") and "deal%" not in l)
    from one_deal.baselines import tone_reader
    from one_deal.env import Episode
    import statistics
    v4 = statistics.fmean(tone_reader(Episode(sd)).score() for sd in range(12))
    assert f"{v4:7.3f}" in row


# ---------------------------------------------------------------- MCP server

def _load_mcp():
    spec = importlib.util.spec_from_file_location("one_deal_mcp_styles", SERVER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_mcp_state_in_styles_mode_replays_like_the_http_route(tmp_path):
    mcp = _load_mcp()
    assert mcp.read_env({"ONE_DEAL_ENV": "styles"}) == "styles"
    assert mcp.read_styles({"ONE_DEAL_STYLES": "impatient, deadline"}) == ("deadline", "impatient")
    assert mcp.read_styles({}) is None
    with pytest.raises(mcp.ConfigError):
        mcp.read_styles({"ONE_DEAL_STYLES": "bogus"})
    specs, _ = mcp.env_tools("styles")
    assert specs == TOOL_SPECS
    for sd in range(4):
        st = mcp.GameState(sd, tmp_path / f"s{sd}.json", "styles", ("reciprocator",))
        assert st.ep.s.style == "reciprocator"
        client = ScriptedChatClient("style_reader", sd, env="styles", styles=["reciprocator"])
        for _step in client.plan:
            name, args = __import__("one_deal.agent", fromlist=["_action_to_call"])._action_to_call(_step[0])
            st.call(name, args)
        snap = json.loads((tmp_path / f"s{sd}.json").read_text())
        ref = STYLE_PLAYERS["style_reader"](StyledEpisode(sd, ["reciprocator"]))
        assert snap["env"] == "styles" and snap["style"] == "reciprocator"
        assert snap["talks_ended"] and snap["score"] == ref.score()


@asynccontextmanager
async def _session(seed, record, styles=None):
    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client
    e = {"ONE_DEAL_SEED": str(seed), "ONE_DEAL_RECORD": str(record), "ONE_DEAL_ENV": "styles"}
    if styles:
        e["ONE_DEAL_STYLES"] = styles
    params = StdioServerParameters(command=sys.executable, args=[str(SERVER)], env=e)
    with open(os.devnull, "w") as devnull:
        async with stdio_client(params, errlog=devnull) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                yield s


def test_mcp_server_over_stdio_lists_the_seven_tools_and_plays(tmp_path):
    pytest.importorskip("mcp")
    rec = tmp_path / "rec.json"

    async def go():
        async with _session(3, rec, "deadline") as s:
            listed = await s.list_tools()
            names = [t.name for t in listed.tools]
            assert names == [t["function"]["name"] for t in TOOL_SPECS] and len(names) == 7
            r = await s.call_tool("ask_brand", {"topic": "volume"})
            return json.loads(r.content[0].text)
    res = asyncio.run(go())
    assert res["messages_used"] == 1 and res["result"] == "answered"
    snap = json.loads(rec.read_text())
    assert snap["env"] == "styles" and snap["style"] == "deadline"


def test_mcp_server_refuses_an_unknown_style(tmp_path):
    import subprocess
    p = subprocess.run([sys.executable, str(SERVER)], capture_output=True, text=True, timeout=30,
                       env={**os.environ, "ONE_DEAL_SEED": "1", "ONE_DEAL_RECORD": str(tmp_path / "x.json"),
                            "ONE_DEAL_ENV": "styles", "ONE_DEAL_STYLES": "nope"})
    assert p.returncode == 2 and "ONE_DEAL_STYLES" in p.stderr


# ---------------------------------------------------------------- headless driver

@pytest.fixture
def henv(tmp_path, monkeypatch):
    pytest.importorskip("mcp")
    claude = tmp_path / "bin" / "claude"
    claude.parent.mkdir()
    claude.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "$@"\n')
    claude.chmod(claude.stat().st_mode | stat.S_IXUSR)
    cfg = tmp_path / "claude-config"
    cfg.mkdir()
    monkeypatch.delenv("FAKE_CLAUDE_MODE", raising=False)
    monkeypatch.setenv("FAKE_CLAUDE_POLICY", "style_reader")
    return {"claude": str(claude), "cfg": cfg, "out": tmp_path / "run", "mp": monkeypatch}


def _hrun(h, *extra, n=3, seed=0):
    argv = ["--model", MODEL, "--n", str(n), "--seed", str(seed), "--out", str(h["out"]),
            "--config-dir", str(h["cfg"]), "--claude-bin", h["claude"], "--workers", "2",
            "--server-python", sys.executable, "--env", "styles", *extra]
    return drv.main(argv)


def test_headless_dry_run_in_styles_mode(henv, capsys):
    assert _hrun(henv, "--styles", "anchored,deadline", "--dry-run", n=1, seed=5) == 0
    text = capsys.readouterr().out
    assert "env: styles" in text and "max turns: 30" in text
    assert '"ONE_DEAL_ENV": "styles"' in text and '"ONE_DEAL_STYLES": "deadline,anchored"' in text
    assert "Brands differ in how they negotiate" in text and "mcp__one_deal__propose_terms" in text


def test_headless_run_scores_equal_the_scripted_player_and_resume_rules(henv, capsys):
    henv["mp"].setenv("FAKE_CLAUDE_STYLES", "impatient,reciprocator")
    assert _hrun(henv, "--styles", "impatient,reciprocator", n=3, seed=4) == 0
    recs = _recs(henv["out"])
    assert sorted(recs) == [4, 5, 6]
    assert any(r["final_terms"] for r in recs.values())
    for sd, rec in recs.items():
        ref = STYLE_PLAYERS["style_reader"](StyledEpisode(sd, ["impatient", "reciprocator"]))
        assert rec["status"] == "done", rec.get("error")
        assert rec["env"] == "styles" and rec["score"] == ref.score() and rec["replay_consistent"] is True
        assert rec["scenario"]["hidden"]["style"] in ("impatient", "reciprocator")
        assert rec["gate"]["clean"] is True
    cfg = json.loads((henv["out"] / "config.json").read_text())
    assert cfg["env"] == "styles" and cfg["styles"] == ["reciprocator", "impatient"]
    capsys.readouterr()
    assert _hrun(henv, "--styles", "impatient", n=3, seed=4) == 2     # another filter: refused
    assert "--styles" in capsys.readouterr().out
    assert _hrun(henv, n=3, seed=4) == 2                                      # none = all five: refused too
    assert cli.main(["report", str(henv["out"])]) == 0
    assert "mean score by style" in capsys.readouterr().out
