"""Parity with the existing runner: the same calls give the same result texts and the same score.

Each game is first played by the existing code: `run_episode` over a `ScriptedChatClient` (what
`one_deal.cli run --scripted` does). The tool calls it made are then fed one by one to the new
toolset; every result text must equal the runner's tool message, and the reward must equal the
runner's score exactly.
"""

import json

import pytest

import supplier_negotiation.gold as gold
from one_deal.agent import ScriptedChatClient, run_episode

from conftest import make_task, score_state

SEEDS = range(200)
PLAYERS = {
    "one-deal": ["oracle", "ladder", "price_haggler", "accept_list", "always_walk"],
    "styles": ["style_oracle", "style_reader", "quick_closer", "ladder", "lowball_accept"],
}


def runner_calls(rec):
    """(name, raw argument string, tool message content) in order, from the runner's record."""
    msgs = rec["messages"]
    results = {m["tool_call_id"]: m["content"] for m in msgs if m["role"] == "tool"}
    out = []
    for m in msgs:
        for tc in m.get("tool_calls") or []:
            out.append((tc["function"]["name"], tc["function"]["arguments"], results[tc["id"]]))
    return out


@pytest.mark.parametrize("variant", ["one-deal", "styles"])
@pytest.mark.parametrize("player_idx", range(5))
async def test_same_results_and_exact_reward(variant, player_idx, driver):
    player = PLAYERS[variant][player_idx]
    for seed in SEEDS:
        rec = run_episode(ScriptedChatClient(player, seed, env=variant), seed, env=variant)
        assert rec["status"] in ("done", "abandoned"), rec
        d = driver(variant=variant, seed=seed)
        for name, raw, want in runner_calls(rec):
            got = await d.call(name, json.loads(raw))
            assert got == want, (variant, player, seed, name)
        task = make_task(variant, seed)
        trace = await score_state(task, d.state)
        assert trace.reward == rec["score"], (variant, player, seed)
        assert trace.rewards["negotiation_score"].score == rec["score"]
        m = trace.metrics
        assert m["messages_used"] == rec["messages_used"]
        assert m["tool_errors"] == rec["tool_errors"]
        assert m["tool_calls"] == rec["tool_calls_total"]
        assert m["abandoned"] == float(rec["abandoned"])
        assert m["deal_signed"] == float(rec["final_terms"] is not None)


async def test_styles_filter_parity(driver):
    """A held-out style: the replayed scenario is the filtered one, as in the existing runner."""
    styles = ["schedule", "reciprocator", "deadline", "anchored"]
    for seed in range(60):
        rec = run_episode(ScriptedChatClient("style_oracle", seed, env="styles", styles=styles), seed,
                          env="styles", styles=styles)
        assert rec["scenario"]["hidden"]["style"] != "impatient"
        d = driver(variant="styles", seed=seed, styles=styles)
        for name, raw, want in runner_calls(rec):
            assert await d.call(name, json.loads(raw)) == want
        trace = await score_state(make_task("styles", seed, styles), d.state)
        assert trace.reward == rec["score"]


async def test_free_calls_do_not_change_the_score(driver):
    """get_forecast / profit_calculator / get_status interleaved with the oracle's play."""
    for seed in range(30):
        calls = gold.gold_calls("one-deal", seed)
        d = driver(seed=seed)
        await d.call("get_forecast")
        await d.call("get_status")
        for c in calls:
            await d.call("get_status")
            await d.call(c.name, c.arguments)
        trace = await score_state(make_task("one-deal", seed), d.state)
        ref = run_episode(ScriptedChatClient("oracle", seed), seed)
        assert trace.reward == ref["score"]
