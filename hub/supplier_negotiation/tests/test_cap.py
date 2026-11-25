"""The tool-call cap: scored exactly as the existing runner scores a capped game."""

import json

import pytest

import supplier_negotiation.gold as gold
from one_deal.agent import ScriptedChatClient, run_episode
from supplier_negotiation.state import NegotiationState, RecordedCall, max_tool_calls, replay

from conftest import make_task, make_trace, score_state


def test_default_cap_is_the_runners_default():
    assert max_tool_calls(None, "one-deal") == 40
    assert max_tool_calls(None, "styles") == 40
    assert max_tool_calls(7, "styles") == 7


async def test_calls_past_the_cap_error_and_are_not_played(driver):
    d = driver(seed=1, cap=3)
    for _ in range(3):
        assert "error" not in json.loads(await d.call("get_status"))
    before = d.state
    out = json.loads(await d.call("accept_offer"))          # the 4th call: would sign the list terms
    assert "tool-call limit of 3" in out["error"]
    assert d.state == before                               # not recorded
    assert not replay(d.state).done
    assert (await score_state(make_task("one-deal", 1, cap=3), d.state)).reward == 0.0


async def test_the_call_that_reaches_the_cap_still_counts(driver):
    """Calls 1..cap run. If call number `cap` ends the talks, the game is scored, as in the runner."""
    d = driver(seed=1, cap=2)
    await d.call("get_status")
    out = json.loads(await d.call("accept_offer"))
    assert out["result"] == "deal"
    trace = await score_state(make_task("one-deal", 1, cap=2), d.state)
    assert trace.metrics["abandoned"] == 0.0
    assert trace.reward == run_episode(ScriptedChatClient("accept_list", 1, call_forecast=False), 1,
                                       max_tool_calls=2)["score"]


@pytest.mark.parametrize("variant", ["one-deal", "styles"])
async def test_exceeding_the_cap_is_scored_as_the_runner_scores_it(variant, driver):
    """For caps 1..8 and many seeds: the runner stops after `cap` calls (abandoned unless the
    game ended by then). A model that kept calling gets errors past the cap in the new toolset;
    the reward and the call count agree with the runner's record."""
    n_abandoned = n_finished = 0
    for cap in range(1, 9):
        for seed in range(0, 60, 2):
            rec = run_episode(ScriptedChatClient("ladder", seed, env=variant), seed, env=variant,
                              max_tool_calls=cap)
            calls = [RecordedCall(name="get_forecast")] + gold.scripted_calls(variant, "ladder", seed)
            d = driver(variant=variant, seed=seed, cap=cap)
            for c in calls:
                await d.call(c.name, c.arguments)
            trace = await score_state(make_task(variant, seed, cap=cap), d.state)
            assert trace.reward == rec["score"], (variant, cap, seed)
            assert trace.metrics["abandoned"] == float(rec["abandoned"])
            assert trace.metrics["tool_calls"] == rec["tool_calls_total"]
            n_abandoned += rec["abandoned"]
            n_finished += not rec["abandoned"]
    assert n_abandoned > 20 and n_finished > 20  # both outcomes are exercised


async def test_stop_condition():
    task = make_task("one-deal", 1, cap=3)
    st = NegotiationState(variant="one-deal", seed=1)
    assert await task.negotiation_over(make_trace(task, st)) is False
    st.calls = [RecordedCall(name="get_status")] * 2
    assert await task.negotiation_over(make_trace(task, st)) is False
    st.calls = [RecordedCall(name="get_status")] * 3                     # cap used up
    assert await task.negotiation_over(make_trace(task, st)) is True
    st.calls = [RecordedCall(name="accept_offer")]                       # talks ended
    assert await task.negotiation_over(make_trace(task, st)) is True
    # an uninitialised state never stops the run
    assert await task.negotiation_over(make_trace(task, NegotiationState())) is False
