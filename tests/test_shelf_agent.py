"""The shelf through the HTTP-route runner: scripted client end to end, abandoned-as-finish,
records, run_many / report / CLI, and refusing to mix environments in one run folder."""

import json

import pytest

from one_deal import cli
from one_deal.agent import DEFAULT_MAX_TOOL_CALLS, ContextFull, ScriptedChatClient, run_episode
from one_deal.runs import EnvMismatch, load_records, report, run_many
from one_deal.shelf.baselines import SHELF_BASELINES
from one_deal.shelf.env import NUDGE, ShelfEpisode
from one_deal.shelf.tools import TOOL_SPECS as SHELF_SPECS
from one_deal.tools import TOOL_SPECS

QUIET = dict(log=lambda *_: None)


def _call(name, args, cid="c1"):
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def _tools_msg(*calls):
    return {"role": "assistant", "content": None, "tool_calls": list(calls)}


class ListClient:
    def __init__(self, replies):
        self.replies = replies
        self.seen = []
        self.tools = []

    def complete(self, messages, tools):
        self.seen.append(json.loads(json.dumps(messages)))
        self.tools.append(tools)
        i = min(len(self.seen) - 1, len(self.replies) - 1)
        return json.loads(json.dumps(self.replies[i]))


TEXT = {"role": "assistant", "content": "thinking"}


@pytest.mark.parametrize("name", sorted(SHELF_BASELINES))
def test_scripted_shelf_players_through_tools_equal_step_action(name):
    for seed in range(12):
        ref = SHELF_BASELINES[name](ShelfEpisode(seed)).result()
        rec = run_episode(ScriptedChatClient(name, seed, env="shelf"), seed, env="shelf", model=name)
        assert rec["status"] == "done", (name, seed, rec["error"])
        assert rec["score"] == ref["score"] and rec["profit"] == ref["profit"]
        assert rec["messages_used"] == ref["messages_used"] and rec["slots_filled"] == ref["slots_filled"]
        assert rec["deals"] == json.loads(json.dumps(ref["deals"])) or rec["deals"] == ref["deals"]
        assert rec["end_reason"] == ref["end_reason"] and rec["outcome"] == ref["end_reason"]
        assert rec["tool_errors"] == 0 and not rec["abandoned"]
        json.dumps(rec)


def test_record_fields_and_layout():
    c = ListClient([_tools_msg(_call("get_shelf", {}, "a"), _call("ask_brand", {"product": "P1", "topic": "volume"}, "b")),
                    _tools_msg(_call("accept_offer", {"product": "P2"}, "c"), _call("finish", {}, "d"))])
    rec = run_episode(c, 3, env="shelf", model="m")
    first = c.seen[0]
    assert [m["role"] for m in first] == ["system", "user"]
    assert first[0]["content"] == ShelfEpisode(3).agent_brief()
    assert "list terms" in first[1]["content"]
    assert c.tools[0] is SHELF_SPECS
    tool_msgs = [m for m in rec["messages"] if m["role"] == "tool"]
    assert '": ' not in tool_msgs[0]["content"]  # compact JSON
    assert rec["env"] == "shelf" and rec["status"] == "done" and rec["outcome"] == "finished"
    assert rec["end_reason"] == "finished" and rec["slots_filled"] == 1 and rec["messages_used"] == 2
    assert rec["brand_messages"] == {"P1": 1, "P2": 1} and rec["brands_contacted"] == 2
    assert rec["messages_on_unlisted"] == 1
    for k in ("score", "profit", "baseline_profit", "best_profit", "units", "total_units", "gmv", "coverage",
              "units_share", "gmv_share", "slots_filled", "messages_used", "deals", "stalls", "repeated_limits",
              "tool_calls", "tool_calls_total", "tool_errors", "text_only_turns", "model_turns", "api_retries",
              "usage", "usage_calls", "usage_totals", "latency_s", "scenario", "messages", "abandoned",
              "abandon_reason", "engine_errors"):
        assert k in rec, k
    d = rec["deals"]["P2"]
    for k in ("terms", "units", "profit", "deal_quality", "brand_surplus", "messages"):
        assert k in d
    assert set(rec["scenario"]) == {"public", "hidden"}
    assert rec["scenario"]["hidden"]["plan"]["slots_filled"] == ShelfEpisode(3).s.plan.slots_filled
    assert rec["tool_calls"] == {"get_shelf": 1, "ask_brand": 1, "accept_offer": 1, "finish": 1}
    ref = ShelfEpisode(3)
    ref.step_action("P1", {"action": "ask", "topic": "volume"})
    ref.step_action("P2", {"action": "accept"})
    assert rec["score"] == ref.finish()["score"]


def _signed_then(*then):
    return [_tools_msg(_call("accept_offer", {"product": "P1"}))] + list(then)


def _ref_score(seed, pid="P1"):
    ep = ShelfEpisode(seed)
    ep.step_action(pid, {"action": "accept"})
    return ep.finish()["score"]


def test_text_only_is_abandoned_but_scored_as_finish():
    c = ListClient(_signed_then(TEXT))
    rec = run_episode(c, 2, env="shelf")
    assert c.seen[2][-1] == {"role": "user", "content": NUDGE}
    assert rec["status"] == "abandoned" and rec["abandoned"] and rec["abandon_reason"] == "text_only"
    assert rec["outcome"] == "abandoned" and rec["end_reason"] == "finished"
    assert rec["slots_filled"] == 1 and rec["score"] == _ref_score(2)
    assert rec["score"] != 0.0


def test_tool_call_cap_default_200_is_scored_as_finish():
    c = ListClient(_signed_then(_tools_msg(_call("get_shelf", {}))))
    rec = run_episode(c, 2, env="shelf")
    assert DEFAULT_MAX_TOOL_CALLS == {"one-deal": 40, "shelf": 200}
    assert rec["abandon_reason"] == "tool_call_cap" and rec["tool_calls_total"] == 200
    assert rec["score"] == _ref_score(2) and rec["slots_filled"] == 1
    rec = run_episode(ListClient(_signed_then(_tools_msg(_call("get_shelf", {})))), 2, env="shelf",
                      max_tool_calls=5)
    assert rec["abandon_reason"] == "tool_call_cap" and rec["tool_calls_total"] == 5


def test_context_full_and_timeout_are_scored_as_finish():
    class Full:
        def __init__(self):
            self.n = 0

        def complete(self, messages, tools):
            self.n += 1
            if self.n == 1:
                return _tools_msg(_call("accept_offer", {"product": "P1"}))
            raise ContextFull("context full")
    rec = run_episode(Full(), 4, env="shelf")
    assert rec["abandon_reason"] == "context_full" and rec["score"] == _ref_score(4)
    rec = run_episode(ListClient(_signed_then(_tools_msg(_call("get_shelf", {})))), 4, env="shelf",
                      episode_timeout=0)
    assert rec["abandon_reason"] == "episode_timeout" and rec["model_turns"] == 0 and rec["score"] == 0.0
    # the timeout is checked before each model call: with time left the episode plays on
    rec = run_episode(ListClient(_signed_then(_tools_msg(_call("finish", {}))))
                      , 4, env="shelf", episode_timeout=3600)
    assert rec["status"] == "done" and rec["score"] == _ref_score(4)


def test_one_deal_keeps_its_rules():
    rec = run_episode(ListClient([TEXT]), 3)
    assert "env" not in rec and rec["score"] == 0.0 and rec["abandon_reason"] == "text_only"
    c = ListClient([_tools_msg(_call("get_status", {}))])
    rec = run_episode(c, 3)
    assert rec["tool_calls_total"] == 40 and c.tools[0] is TOOL_SPECS
    rec = run_episode(ListClient([_tools_msg(_call("get_status", {}))]), 3, episode_timeout=0)
    assert rec["abandon_reason"] == "episode_timeout" and rec["score"] == 0.0


def test_api_error_is_an_error_not_scored():
    class Boom:
        def complete(self, messages, tools):
            raise ValueError("kaput")
    rec = run_episode(Boom(), 1, env="shelf")
    assert rec["status"] == "error" and rec["score"] is None and rec["outcome"] == "error"


def test_unknown_env_refused():
    with pytest.raises(ValueError):
        run_episode(ListClient([TEXT]), 1, env="shelves")


# ------------------------------------------------------------------ run_many / report / resume

def test_run_many_and_report_end_to_end(tmp_path):
    out = tmp_path / "shelf"
    f = lambda sd: ScriptedChatClient("explore_narrow", sd, env="shelf")
    r = run_many(f, range(6), out, env="shelf", model_name="scripted", workers=3, **QUIET)
    assert r["written"] == 6 and r["errors"] == 0
    cfg = json.loads((out / "config.json").read_text())
    assert cfg["env"] == "shelf" and cfg["max_tool_calls"] == 200
    r = run_many(f, range(8), out, env="shelf", model_name="scripted", **QUIET)
    assert r["written"] == 2 and r["skipped"] == 6
    recs = load_records(out)
    for rec in recs:
        assert rec["score"] == SHELF_BASELINES["explore_narrow"](ShelfEpisode(rec["seed"])).result()["score"]
    txt = report(out, price_in_miss=1.0, price_out=2.0)
    for needle in ("env: shelf", "episodes: 8 seeds (8 scored, 0 errored", "score: mean", "median",
                   "units_share", "gmv_share", "coverage", "slots filled: mean", "messages used: mean",
                   "brands contacted", "messages per contacted brand", "share of messages on brands not listed",
                   "deal_quality", "ended by: finished", "slots_full", "budget_spent", "abandoned",
                   "tokens over all 8 episode lines", "cost at $1", "histogram of scores", ">=0.95 |",
                   "scripted shelf players on the same 8 seeds", "explore_narrow", "oracle   "):
        assert needle in txt, needle


def test_report_counts_abandoned_shelf_episodes(tmp_path):
    out = tmp_path / "ab"
    run_many(lambda sd: ListClient(_signed_then(TEXT)), [2, 3], out, env="shelf", model_name="m", **QUIET)
    txt = report(out, with_baselines=False)
    assert "abandoned (scored as finish): 2 (text_only 2)" in txt
    assert "abandoned 100.0% (2)" in txt


def test_resume_refuses_another_env(tmp_path):
    out = tmp_path / "x"
    run_many(lambda sd: ScriptedChatClient("tone_reader", sd), range(2), out, model_name="m", **QUIET)
    before = (out / "config.json").read_text()
    with pytest.raises(EnvMismatch):
        run_many(lambda sd: ScriptedChatClient("oracle", sd, env="shelf"), range(3), out, env="shelf",
                 model_name="m", **QUIET)
    assert (out / "config.json").read_text() == before and len(load_records(out)) == 2
    out2 = tmp_path / "y"
    run_many(lambda sd: ScriptedChatClient("oracle", sd, env="shelf"), range(2), out2, env="shelf",
             model_name="m", **QUIET)
    with pytest.raises(EnvMismatch):
        run_many(lambda sd: ScriptedChatClient("tone_reader", sd), range(3), out2, model_name="m", **QUIET)
    # a folder with one-deal records but no config is also refused
    (out / "config.json").unlink()
    with pytest.raises(EnvMismatch):
        run_many(lambda sd: ScriptedChatClient("oracle", sd, env="shelf"), range(3), out, env="shelf",
                 model_name="m", **QUIET)


def test_cli_shelf_run_report_and_refusal(tmp_path, capsys):
    out = tmp_path / "demo"
    assert cli.main(["run", "--env", "shelf", "--scripted", "haggle_even", "--n", "4", "--out", str(out)]) == 0
    assert cli.main(["report", str(out)]) == 0
    text = capsys.readouterr().out
    assert "env: shelf" in text and "haggle_even" in text
    assert cli.main(["report", str(out), "--env", "one-deal"]) == 2
    assert cli.main(["run", "--scripted", "tone_reader", "--n", "2", "--out", str(out)]) == 2
    assert "refusing to run" in capsys.readouterr().err
    assert cli.main(["run", "--env", "shelf", "--scripted", "tone_reader", "--n", "1",
                     "--out", str(tmp_path / "z")]) == 2  # a one-deal player name
    cfg = json.loads((out / "config.json").read_text())
    assert cfg["env"] == "shelf" and cfg["max_tool_calls"] == 200


def test_cli_shelf_show_agent(capsys):
    assert cli.main(["shelf-show", "--seed", "2", "--agent"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("You are the category manager") and "KICKOFF" in out and "HIDDEN" not in out
