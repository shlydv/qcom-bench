"""The season through the HTTP-route runner: scripted client end to end, abandoned seasons completed by the
default, records, run_many / report / CLI, resume and refusing to mix environments in one run folder."""

import json

import pytest

from one_deal import cli
from one_deal.agent import (DEFAULT_MAX_TOOL_CALLS, SEASON_MAX_TOOL_CALLS, ContextFull, ScriptedChatClient,
                            default_max_tool_calls, run_episode)
from one_deal.runs import EnvMismatch, load_records, report, run_many
from one_deal.season import tools as T
from one_deal.season.brief import NUDGE, kickoff
from one_deal.season.env import SeasonEpisode
from one_deal.season.registry import all_players

QUIET = dict(log=lambda *_: None)


def _call(name, args, cid="c1"):
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def _tools_msg(*calls):
    return {"role": "assistant", "content": None, "tool_calls": list(calls)}


class ListClient:
    def __init__(self, replies):
        self.replies, self.seen, self.tools = replies, [], []

    def complete(self, messages, tools):
        self.seen.append(json.loads(json.dumps(messages)))
        self.tools.append(tools)
        return json.loads(json.dumps(self.replies[min(len(self.seen) - 1, len(self.replies) - 1)]))


TEXT = {"role": "assistant", "content": "thinking"}


@pytest.mark.parametrize("name", ["squeezer", "relationship", "early_bettor", "simple_haggler", "list_terms_top5",
                                  "hoarder", "forward_buyer", "reset_cycler", "pool_dumper", "do_nothing"])
def test_scripted_players_through_the_tools_equal_the_engine(name):
    for seed in range(4):
        ref = all_players()[name](SeasonEpisode(seed)).result()
        rec = run_episode(ScriptedChatClient(name, seed, env="season"), seed, env="season", model=name)
        assert rec["status"] == "done", (name, seed, rec["error"])
        assert rec["profit"] == ref["profit"] and rec["score"] == ref["score"]
        assert rec["messages_used"] == ref["messages_used"] and rec["units"] == ref["units"]
        assert rec["tool_errors"] == 0 and not rec["abandoned"] and rec["env"] == "season"
        json.dumps(rec)


def test_record_fields_and_layout():
    rec = run_episode(ScriptedChatClient("squeezer", 3, env="season"), 3, env="season", model="m")
    assert [m["role"] for m in rec["messages"][:2]] == ["system", "user"]
    assert rec["messages"][0]["content"] == T.SeasonToolEpisode(3).agent_brief()
    assert rec["messages"][1]["content"] == kickoff(T.SeasonToolEpisode(3))
    for k in ("score", "profit", "reference_profit", "zero_point", "planner_profit", "assortment", "deals",
              "messages_by_review", "messages_used", "units", "lost_sales", "leftover_units", "write_off",
              "goodwill_path", "launches_listed", "launch_outcomes", "tool_calls", "tool_calls_total",
              "tool_errors", "text_only_turns", "model_turns", "api_retries", "usage", "usage_calls",
              "usage_totals", "latency_s", "scenario", "messages", "abandoned", "abandon_reason",
              "abandoned_at", "engine_errors", "per_period", "per_product", "outcome"):
        assert k in rec, k
    assert rec["reference_profit"] == rec["planner_profit"] and rec["outcome"] == "done"
    assert len(rec["assortment"]) == 3 and set(rec["launch_outcomes"]) == {"hit", "ok", "flop"}
    for cyc in rec["assortment"]:
        for d in cyc:
            assert d["status"] in ("launch", "established") and d["outcome"] in ("hit", "ok", "flop", "established")
    assert sum(rec["launch_outcomes"].values()) == rec["launches_listed"]
    assert set(rec["scenario"]) == {"public", "hidden"} and "regime" in rec["scenario"]["hidden"]
    assert rec["tool_calls"]["place_orders"] == 6 and rec["tool_calls"]["close_review"] == 3
    d = rec["deals"][0]
    for k in ("pid", "terms", "messages", "brand_surplus_share", "ordered", "sold"):
        assert k in d


def test_tool_call_cap_defaults():
    assert DEFAULT_MAX_TOOL_CALLS == {"one-deal": 40, "shelf": 200}      # unchanged
    assert SEASON_MAX_TOOL_CALLS == 300 == default_max_tool_calls("season")
    assert default_max_tool_calls("shelf") == 200 and default_max_tool_calls("one-deal") == 40
    c = ListClient([_tools_msg(_call("get_status", {}))])
    rec = run_episode(c, 3, env="season")
    assert rec["abandon_reason"] == "tool_call_cap" and rec["tool_calls_total"] == 300
    assert c.tools[0] is T.TOOL_SPECS
    rec = run_episode(ListClient([_tools_msg(_call("get_status", {}))]), 3, env="season", max_tool_calls=5)
    assert rec["tool_calls_total"] == 5


def _ref_abandoned(seed, actions):
    """Engine reference: the given accepts/orders, then the default (close reviews, order nothing)."""
    ep = SeasonEpisode(seed)
    for pid in actions:
        ep.step_action(pid, {"action": "accept"})
    ep.close_review()
    ep.place_orders({pid: 100 for pid in actions})
    while ep.phase != "done":
        ep.close_review() if ep.phase == "review" else ep.place_orders({})
    return ep


def test_abandoned_season_is_completed_by_the_default_and_scored():
    first = [_tools_msg(_call("accept_offer", {"product": "P1"}), _call("close_review", {}),
                        _call("place_orders", {"orders": {"P1": 100}}))]
    c = ListClient(first + [TEXT])
    rec = run_episode(c, 2, env="season")
    assert c.seen[2][-1] == {"role": "user", "content": NUDGE}
    assert rec["status"] == "abandoned" and rec["abandoned"] and rec["abandon_reason"] == "text_only"
    assert rec["outcome"] == "abandoned" and rec["abandoned_at"] == {"phase": "orders", "t": 2, "review": 1}
    ref = _ref_abandoned(2, ["P1"])
    assert rec["profit"] == pytest.approx(ref.profit()) and rec["score"] == ref.result()["score"]
    # timeout before the first model call: nothing signed, all filler: score 0
    rec = run_episode(ListClient(first), 2, env="season", episode_timeout=0)
    assert rec["abandon_reason"] == "episode_timeout" and rec["model_turns"] == 0
    assert rec["profit"] == rec["zero_point"] and rec["score"] == 0.0
    assert rec["abandoned_at"] == {"phase": "review", "t": 1, "review": 1}

    class Full:
        n = 0

        def complete(self, messages, tools):
            Full.n += 1
            if Full.n == 1:
                return first[0]
            raise ContextFull("full")
    rec = run_episode(Full(), 2, env="season")
    assert rec["abandon_reason"] == "context_full" and rec["score"] == ref.result()["score"]


def test_api_error_is_an_error_not_scored():
    class Boom:
        def complete(self, messages, tools):
            raise ValueError("kaput")
    rec = run_episode(Boom(), 1, env="season")
    assert rec["status"] == "error" and rec["score"] is None and rec["outcome"] == "error"
    assert rec["env"] == "season" and "kaput" in rec["error"]


def test_run_many_report_end_to_end_and_resume(tmp_path):
    out = tmp_path / "season"
    f = lambda sd: ScriptedChatClient("squeezer", sd, env="season")
    r = run_many(f, range(4), out, env="season", model_name="scripted", workers=2, **QUIET)
    assert r["written"] == 4 and r["errors"] == 0
    cfg = json.loads((out / "config.json").read_text())
    assert cfg["env"] == "season" and cfg["max_tool_calls"] == 300
    r = run_many(f, range(6), out, env="season", model_name="scripted", **QUIET)
    assert r["written"] == 2 and r["skipped"] == 4
    recs = load_records(out)
    for rec in recs:
        assert rec["score"] == all_players()["squeezer"](SeasonEpisode(rec["seed"])).result()["score"]
    txt = report(out, price_in_miss=1.0, price_out=2.0)
    for needle in ("env: season", "episodes: 6 seeds (6 scored, 0 errored", "score: mean", "median",
                   "messages used: mean", "by review (r1/r2/r3)", "launches listed per season", "hit ", "flop ",
                   "lost sales", "write-off", "mean brand surplus share", "abandoned (completed by default",
                   "tool calls per episode", "calls by tool", "tokens over all 6 episode lines", "cost at $1",
                   "histogram of scores", "scripted season players on the same 6 seeds", "squeezer",
                   "relationship", "early_bettor", "simple_haggler", "list_terms_top5"):
        assert needle in txt, needle


def test_report_counts_abandoned_seasons(tmp_path):
    out = tmp_path / "ab"
    first = _tools_msg(_call("accept_offer", {"product": "P1"}))
    run_many(lambda sd: ListClient([first, TEXT]), [2, 3], out, env="season", model_name="m", **QUIET)
    txt = report(out, with_baselines=False)
    assert "abandoned (completed by default and scored): 2 (text_only 2)" in txt


def test_resume_retry_errors_and_env_mixing_refused(tmp_path):
    class Boom:
        def complete(self, messages, tools):
            raise ValueError("kaput")
    out = tmp_path / "e"
    r = run_many(lambda sd: Boom(), [0, 1], out, env="season", model_name="m", **QUIET)
    assert r["errors"] == 2
    r = run_many(lambda sd: ScriptedChatClient("simple_haggler", sd, env="season"), [0, 1], out, env="season",
                 model_name="m", **QUIET)
    assert r["written"] == 0 and r["skipped"] == 2                       # errored seeds are skipped ...
    r = run_many(lambda sd: ScriptedChatClient("simple_haggler", sd, env="season"), [0, 1], out, env="season",
                 model_name="m", retry_errors=True, **QUIET)
    assert r["written"] == 2 and r["errors"] == 0                        # ... unless --retry-errors
    assert "superseded" in report(out, with_baselines=False)
    with pytest.raises(EnvMismatch):
        run_many(lambda sd: ScriptedChatClient("tone_reader", sd), range(3), out, model_name="m", **QUIET)
    with pytest.raises(EnvMismatch):
        run_many(lambda sd: ScriptedChatClient("oracle", sd, env="shelf"), range(3), out, env="shelf",
                 model_name="m", **QUIET)
    out2 = tmp_path / "o"
    run_many(lambda sd: ScriptedChatClient("tone_reader", sd), range(2), out2, model_name="m", **QUIET)
    before = (out2 / "config.json").read_text()
    with pytest.raises(EnvMismatch):
        run_many(lambda sd: ScriptedChatClient("squeezer", sd, env="season"), range(3), out2, env="season",
                 model_name="m", **QUIET)
    assert (out2 / "config.json").read_text() == before and len(load_records(out2)) == 2


def test_cli_season_run_report_and_refusal(tmp_path, capsys):
    out = tmp_path / "demo"
    assert cli.main(["run", "--env", "season", "--scripted", "relationship", "--n", "3", "--out", str(out)]) == 0
    assert cli.main(["report", str(out), "--no-baselines"]) == 0
    text = capsys.readouterr().out
    assert "env: season" in text and "scripted:relationship" in text
    assert cli.main(["report", str(out), "--env", "one-deal"]) == 2
    assert cli.main(["run", "--scripted", "tone_reader", "--n", "2", "--out", str(out)]) == 2
    assert cli.main(["run", "--env", "season", "--scripted", "tone_reader", "--n", "1",
                     "--out", str(tmp_path / "z")]) == 2                  # not a season player
    cfg = json.loads((out / "config.json").read_text())
    assert cfg["env"] == "season" and cfg["max_tool_calls"] == 300
    assert cli.main(["run", "--env", "season", "--scripted", "squeezer", "--n", "1", "--out", str(tmp_path / "t"),
                     "--max-tool-calls", "5", "--episode-timeout", "100"]) == 0
    rec = load_records(tmp_path / "t")[0]
    assert rec["status"] == "abandoned" and rec["abandon_reason"] == "tool_call_cap"
    assert json.loads((tmp_path / "t" / "config.json").read_text())["episode_timeout"] == 100


def test_cli_season_show_agent(capsys):
    assert cli.main(["season-show", "--seed", "2", "--agent"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("You are the category manager") and "KICKOFF" in out and "HIDDEN" not in out
    assert cli.main(["season-show", "--seed", "2", "--player", "squeezer"]) == 0
    assert "HIDDEN" in capsys.readouterr().out
