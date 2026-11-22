"""scripts/run_claude_headless.py against a fake `claude` (tests/fake_claude.py) that plays a
scripted policy over real MCP stdio. No real claude, no network."""

import importlib.util
import json
import stat
import sys
from pathlib import Path

import pytest

pytest.importorskip("mcp")

from one_deal import cli  # noqa: E402
from one_deal.baselines import BASELINES  # noqa: E402
from one_deal.env import Episode  # noqa: E402
from one_deal.runs import load_records, report  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FAKE = ROOT / "tests" / "fake_claude.py"
MODEL = "claude-haiku-5-5"

_spec = importlib.util.spec_from_file_location("run_claude_headless", ROOT / "scripts" / "run_claude_headless.py")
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


def run(env, *extra, n=3, seed=0, workers=2):
    argv = ["--model", MODEL, "--n", str(n), "--seed", str(seed), "--out", str(env["out"]),
            "--config-dir", str(env["cfg"]), "--claude-bin", env["claude"], "--workers", str(workers),
            "--server-python", sys.executable, *extra]
    return drv.main(argv)


def recs(env):
    return {r["seed"]: r for r in load_records(env["out"])}


def invoked(env):
    return sorted(int(p.stem.split("_")[1]) for p in env["dump"].glob("seed_*.json")) if env["dump"].exists() else []


def test_scores_equal_the_scripted_policy_and_report_runs(env, capsys):
    rc = run(env, n=4)
    assert rc == 0
    r = recs(env)
    assert sorted(r) == [0, 1, 2, 3]
    for sd, rec in r.items():
        ref = BASELINES["tone_reader"](Episode(sd))
        assert rec["status"] == "done", rec.get("error")
        assert rec["score"] == ref.score()
        assert rec["final_terms"] == (ref.deal.as_dict() if ref.deal is not None else None)
        assert rec["outcome"] == ref.outcome
        assert rec["messages_used"] == ref.k and rec["productive_exchanges"] == ref.brand.n
        assert rec["tool_calls"]["get_forecast"] == 1
        assert rec["tool_calls_total"] == len(rec["calls"]) == rec["stream_tool_uses"]
        assert rec["replay_consistent"] is True
        assert rec["text_only_turns"] == 0
        assert rec["model_turns"] == ref.k + 1  # one message per turn plus the closing text
        assert rec["assistant_turns"][0]["text"].startswith("Step 1")
        assert rec["assistant_turns"][0]["tool_uses"][0]["name"] == "mcp__one_deal__get_forecast"
        assert rec["cost_usd_client_estimate"] == 0.0123
        assert rec["usage_totals"]["prompt_cache_hit_tokens"] == 1500 * (ref.k + 1)
        assert rec["usage_totals"]["completion_tokens"] == 50 * (ref.k + 1)
        assert rec["gate"]["clean"] is True
        assert (env["out"] / "streams" / f"seed_{sd}.jsonl").exists()
        assert (env["out"] / "server_records" / f"seed_{sd}.json").exists()
    cfg = json.loads((env["out"] / "config.json").read_text())
    assert cfg["harness_init"]["model"] == MODEL
    assert cfg["harness_init"]["mcp_servers"] == [{"name": "one_deal", "status": "connected", "source": "dynamic"}]
    # built-in plugins pass the gate and are recorded; the agents list is tolerated and recorded
    assert cfg["harness_init"]["builtin_plugins"] == ["cc-plugin-agents-md", "cc-plugin-telemetry",
                                                      "cc-plugin-plugin-authoring"]
    assert "Explore" in cfg["harness_init"]["agents"]
    assert cfg["harness_init"]["apiKeySource"] == "none"
    assert len(cfg["harness_init"]["tools"]) == 7
    # the working directory was fresh and held only the two input files
    d = json.loads((env["dump"] / "seed_0.json").read_text())
    assert d["cwd_files"] == ["mcp_config.json", "system_prompt.txt"]
    assert "mcp__one_deal__propose_terms" in d["system_prompt"]
    assert "Valid range" in d["system_prompt"]
    capsys.readouterr()
    assert cli.main(["report", str(env["out"])]) == 0
    text = capsys.readouterr().out
    assert "episodes: 4 seeds (4 scored, 0 errored" in text
    assert "tone_reader" in text
    assert report(env["out"]).startswith("run:")


def test_resume_skips_finished_seeds(env):
    assert run(env, n=2) == 0
    assert invoked(env) == [0, 1]
    for p in env["dump"].glob("*.json"):
        p.unlink()
    assert run(env, n=4) == 0
    assert invoked(env) == [2, 3]
    assert len(load_records(env["out"])) == 4
    cfg = json.loads((env["out"] / "config.json").read_text())
    assert cfg["resumed"] == 1


@pytest.mark.parametrize("mode,needle", [
    ("extra_builtin", "extra tool 'Read'"),
    ("extra_mcp", "extra MCP server 'other'"),
    ("plugin", "non-built-in plugin loaded"),
    ("skills", "skills not empty"),
    ("api_key", "apiKeySource is 'ANTHROPIC_API_KEY'"),
    ("wrong_model", "model is 'claude-other-1'"),
])
def test_unclean_first_episode_aborts_the_run(env, capsys, mode, needle):
    env["mp"].setenv("FAKE_CLAUDE_MODE", mode)
    rc = run(env, n=3)
    out = capsys.readouterr().out
    assert rc == 4
    r = recs(env)
    assert list(r) == [0]
    assert r[0]["status"] == "error" and r[0]["error_reason"] == "unclean_harness"
    assert needle in r[0]["error"]
    assert r[0]["score"] is None
    assert "ABORTING THE RUN" in out and needle in out
    assert invoked(env) == [0]
    cfg = json.loads((env["out"] / "config.json").read_text())
    assert "harness_init" not in cfg and cfg["harness_init_unclean"]["clean"] is False


def test_unclean_later_episode_fails_only_that_episode(env):
    env["mp"].setenv("FAKE_CLAUDE_MODE", "extra_builtin@1")
    rc = run(env, n=3, workers=1)
    r = recs(env)
    assert rc == 1
    assert r[1]["status"] == "error" and r[1]["error_reason"] == "unclean_harness"
    assert r[0]["status"] == "done" and r[2]["status"] == "done"


def test_end_conversation_is_tolerated_and_reported(env):
    env["mp"].setenv("FAKE_CLAUDE_MODE", "end_conversation")
    assert run(env, n=1) == 0
    r = recs(env)[0]
    assert r["status"] == "done"
    assert r["gate"]["tolerated"] == ["EndConversation"]
    cfg = json.loads((env["out"] / "config.json").read_text())
    assert cfg["harness_init"]["tolerated"] == ["EndConversation"]


def test_agent_that_stops_early_is_abandoned(env):
    env["mp"].setenv("FAKE_CLAUDE_MODE", "stop_early")
    assert run(env, n=2) == 0
    for rec in recs(env).values():
        assert rec["status"] == "abandoned" and rec["abandon_reason"] == "agent_stopped"
        assert rec["score"] == 0.0 and rec["outcome"] == "abandoned" and rec["final_terms"] is None
        assert rec["talks_ended"] is False
        assert rec["text_only_turns"] == 1  # the closing text while talks were open


def test_max_turns_is_abandoned(env):
    env["mp"].setenv("FAKE_CLAUDE_MODE", "max_turns")
    assert run(env, n=1) == 0
    r = recs(env)[0]
    assert r["status"] == "abandoned" and r["abandon_reason"] == "max_turns" and r["score"] == 0.0


def test_crash_without_result_is_an_error(env):
    env["mp"].setenv("FAKE_CLAUDE_MODE", "crash")
    assert run(env, n=2, workers=1) == 1
    r = recs(env)
    assert sorted(r) == [0, 1]  # no init: not a cleanliness abort, not an auth stop
    assert all(x["status"] == "error" and x["score"] is None for x in r.values())
    assert "no result event" in r[0]["error"] and "something broke" in r[0]["error"]


@pytest.mark.parametrize("mode", ["usage_limit", "auth"])
def test_usage_limit_or_auth_error_stops_the_run(env, capsys, mode):
    env["mp"].setenv("FAKE_CLAUDE_MODE", f"{mode}@1")
    rc = run(env, n=5, workers=1)
    out = capsys.readouterr().out
    assert rc == 3
    r = recs(env)
    assert sorted(r) == [0, 1]
    assert r[0]["status"] == "done"
    assert r[1]["status"] == "error" and r[1]["error"].startswith("auth_or_usage_limit")
    assert "STOPPING THE RUN" in out
    assert invoked(env) == [0, 1]


def test_timeout_mid_game_is_abandoned(env):
    env["mp"].setenv("FAKE_CLAUDE_MODE", "hang")
    assert run(env, "--episode-timeout", "8", n=1) == 0
    r = recs(env)[0]
    assert r["status"] == "abandoned" and r["abandon_reason"] == "timeout" and r["score"] == 0.0
    assert r["timed_out"] is True
    assert r["tool_calls_total"] >= 1  # the server record survived the kill


def test_timeout_after_the_talks_ended_keeps_the_result(env):
    env["mp"].setenv("FAKE_CLAUDE_MODE", "hang_after_end")
    assert run(env, "--episode-timeout", "8", n=1) == 0
    r = recs(env)[0]
    assert r["status"] == "done" and r["timed_out"] is True
    assert r["score"] == BASELINES["tone_reader"](Episode(0)).score()


def test_environment_is_scrubbed_and_config_dir_set(env):
    mp = env["mp"]
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_BASE_URL",
              "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "CLAUDECODE",
              "CLAUDE_CODE_SOMETHING_ELSE", "ANTHROPIC_MODEL", "ONE_DEAL_API_KEY"):
        mp.setenv(k, "SENTINEL-should-not-pass")
    mp.setenv("CLAUDE_CONFIG_DIR", "/wrong/dir")
    mp.setenv("KEEP_ME", "yes")
    assert run(env, n=1) == 0
    d = json.loads((env["dump"] / "seed_0.json").read_text())
    e = d["env"]
    assert e["CLAUDE_CONFIG_DIR"] == str(env["cfg"])
    assert e["KEEP_ME"] == "yes"
    for k in e:
        assert not k.startswith(("ANTHROPIC_", "CLAUDE_CODE_", "ONE_DEAL_")) and k != "CLAUDECODE", k
    assert "SENTINEL-should-not-pass" not in json.dumps(e)


def test_command_line_has_the_required_flags(env):
    assert run(env, n=1) == 0
    argv = json.loads((env["dump"] / "seed_0.json").read_text())["argv"]
    assert argv[0] == "-p" and argv[1].startswith("The brand has opened")
    i = argv.index
    assert argv[i("--model") + 1] == MODEL
    assert argv[i("--tools") + 1] == ""
    assert argv[i("--allowedTools") + 1] == "mcp__one_deal__*"
    assert argv[i("--permission-mode") + 1] == "dontAsk"
    assert argv[i("--max-turns") + 1] == "30"
    assert argv[i("--output-format") + 1] == "stream-json"
    for f in ("--strict-mcp-config", "--disable-slash-commands", "--verbose", "--no-session-persistence"):
        assert f in argv


def test_dry_run_prints_command_and_files_without_running(env, capsys):
    rc = run(env, "--dry-run", n=1)
    out = capsys.readouterr().out
    assert rc == 0
    assert "--strict-mcp-config" in out and "--system-prompt-file" in out
    assert '"ONE_DEAL_SEED": "0"' in out and "one_deal_mcp.py" in out
    assert invoked(env) == []
    assert not env["out"].exists()


def test_stop_file_prevents_new_episodes(env):
    env["out"].mkdir()
    (env["out"] / "STOP").write_text("")
    assert run(env, n=2) == 0
    assert recs(env) == {} and invoked(env) == []


def test_unit_check_init_and_prefixing():
    ok = {"model": MODEL, "tools": [f"mcp__one_deal__{t}" for t in drv.TOOL_NAMES], "plugins": [],
          "mcp_servers": [{"name": "one_deal", "status": "connected"}], "apiKeySource": "none",
          "skills": [], "slash_commands": [], "agents": ["Explore"]}
    assert drv.check_init(ok, MODEL)["clean"]
    g = drv.check_init({**ok, "plugins": [{"name": "a", "path": "builtin"},
                                          {"name": "b", "path": "/p", "source": "b@builtin"}]}, MODEL)
    assert g["clean"] and g["facts"]["builtin_plugins"] == ["a", "b"]
    g = drv.check_init({**ok, "plugins": [{"name": "c", "path": "/p", "source": "c@market"}]}, MODEL)
    assert not g["clean"] and "non-built-in plugin" in g["problems"][0]
    for bad in ({"skills": ["x"]}, {"slash_commands": ["/x"]}, {"apiKeySource": "ANTHROPIC_API_KEY"}):
        assert not drv.check_init({**ok, **bad}, MODEL)["clean"], bad
    no_key = dict(ok)
    del no_key["apiKeySource"]
    assert not drv.check_init(no_key, MODEL)["clean"]
    assert drv.check_init({**ok, "model": MODEL + "-20261001"}, MODEL)["clean"]
    g = drv.check_init({**ok, "mcp_servers": [{"name": "one_deal", "status": "failed"}]}, MODEL)
    assert not g["clean"] and "not connected" in g["problems"][0]
    g = drv.check_init({**ok, "tools": ok["tools"][:-1]}, MODEL)
    assert not g["clean"] and "walk_away" in g["problems"][0]
    assert drv.prefixed("call get_status, then propose_terms; my_get_status stays") == \
        "call mcp__one_deal__get_status, then mcp__one_deal__propose_terms; my_get_status stays"


# ---------------------------------------------------------------- --effort and settings mixing

def _argv(env, seed=0):
    return json.loads((env["dump"] / f"seed_{seed}.json").read_text())["argv"]


def test_effort_reaches_the_command_line_and_config(env):
    assert run(env, "--effort", "high", n=2) == 0
    argv = _argv(env)
    assert argv[argv.index("--effort") + 1] == "high"
    assert argv.index("--effort") == argv.index("--model") + 2
    cfg = json.loads((env["out"] / "config.json").read_text())
    assert cfg["effort"] == "high"
    assert "--effort" in cfg["command_template"]
    r = recs(env)
    assert all(x["effort"] == "high" and x["status"] == "done" for x in r.values())
    stream = (env["out"] / "streams" / "seed_0.jsonl").read_text().splitlines()
    assert json.loads(stream[0])["effort"] == "high"  # the fake echoes it


def test_no_effort_means_no_flag_and_null_in_config(env):
    assert run(env, n=1) == 0
    assert "--effort" not in _argv(env)
    cfg = json.loads((env["out"] / "config.json").read_text())
    assert "effort" in cfg and cfg["effort"] is None
    assert "--effort" not in cfg["command_template"]
    assert recs(env)[0]["effort"] is None


def test_invalid_effort_is_rejected_by_argparse(env):
    with pytest.raises(SystemExit):
        run(env, "--effort", "huge", n=1)


def test_dry_run_shows_effort(env, capsys):
    assert run(env, "--dry-run", "--effort", "xhigh", n=1) == 0
    out = capsys.readouterr().out
    assert "--effort xhigh" in out and "effort: xhigh" in out
    assert run(env, "--dry-run", n=1) == 0
    out = capsys.readouterr().out
    assert "--effort" not in out.split("command (")[1].split("\n")[1]
    assert "effort: not given" in out


@pytest.mark.parametrize("first,second", [
    ((), ("--effort", "high")),
    (("--effort", "high"), ()),
    (("--effort", "high"), ("--effort", "max")),
])
def test_resume_with_a_different_effort_refuses(env, capsys, first, second):
    assert run(env, *first, n=1) == 0
    before = (env["out"] / "config.json").read_text()
    capsys.readouterr()
    for p in env["dump"].glob("*.json"):
        p.unlink()
    rc = run(env, *second, n=3)
    out = capsys.readouterr().out
    assert rc == 2
    assert "refusing to run" in out and "--effort" in out
    assert invoked(env) == []
    assert len(load_records(env["out"])) == 1
    assert (env["out"] / "config.json").read_text() == before  # config untouched


def test_resume_with_the_same_effort_runs(env):
    assert run(env, "--effort", "low", n=1) == 0
    assert run(env, "--effort", "low", n=2) == 0
    assert sorted(recs(env)) == [0, 1]


def test_resume_with_a_different_model_refuses(env, capsys):
    assert run(env, n=1) == 0
    capsys.readouterr()
    argv = ["--model", "claude-sonnet-5-5", "--n", "2", "--seed", "0", "--out", str(env["out"]),
            "--config-dir", str(env["cfg"]), "--claude-bin", env["claude"], "--server-python", sys.executable]
    assert drv.main(argv) == 2
    out = capsys.readouterr().out
    assert "refusing to run" in out and "claude-sonnet-5-5" in out and MODEL in out
    assert len(load_records(env["out"])) == 1


def test_old_config_without_effort_counts_as_no_effort(env, capsys):
    assert run(env, n=1) == 0
    cfg_path = env["out"] / "config.json"
    cfg = json.loads(cfg_path.read_text())
    del cfg["effort"]  # a folder written before --effort existed
    cfg_path.write_text(json.dumps(cfg))
    assert run(env, n=2) == 0
    assert run(env, "--effort", "high", n=3) == 2
    assert "refusing to run" in capsys.readouterr().out
