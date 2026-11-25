"""The state is plain data and the engine is deterministic, so a replay reaches the same game."""

import json
import math

import pytest
from pydantic import TypeAdapter

import supplier_negotiation.gold as gold
from supplier_negotiation.state import NegotiationState, RecordedCall, replay

from conftest import ADAPTER, make_task, score_state


def test_state_fields_are_plain_data():
    st = NegotiationState(variant="styles", seed=7, styles=["schedule", "deadline"],
                          calls=[RecordedCall(name="ask_brand", arguments={"topic": "volume"})])
    dumped = st.model_dump(mode="json")
    assert json.loads(json.dumps(dumped)) == dumped
    assert set(dumped) == {"artifacts", "variant", "seed", "styles", "calls"}  # artifacts: library base field, unused
    assert dumped["artifacts"] == {}
    assert ADAPTER.validate_json(ADAPTER.dump_json(st)) == st


@pytest.mark.parametrize("variant", ["one-deal", "styles"])
def test_replay_is_deterministic(variant):
    for seed in range(40):
        calls = gold.scripted_calls(variant, "ladder", seed)
        st = NegotiationState(variant=variant, seed=seed, calls=calls)
        a, b = replay(st), replay(st)
        assert a.transcript == b.transcript
        assert a.infos == b.infos
        assert (a.done, a.deal, a.outcome, a.k) == (b.done, b.deal, b.outcome, b.k)


async def test_serialise_mid_game_restore_continue(driver):
    """Stop after every possible number of calls, restore from the JSON blob into a fresh
    toolset, finish the game: same texts and same reward as the uninterrupted game."""
    for variant in ("one-deal", "styles"):
        for seed in range(0, 40, 3):
            calls = [RecordedCall(name="get_forecast")] + gold.scripted_calls(variant, "ladder", seed)
            ref = driver(variant=variant, seed=seed)
            ref_texts = [await ref.call(c.name, c.arguments) for c in calls]
            ref_trace = await score_state(make_task(variant, seed), ref.state)
            for cut in range(len(calls) + 1):
                first = driver(variant=variant, seed=seed)
                texts = [await first.call(c.name, c.arguments) for c in calls[:cut]]
                saved = first.blob                      # serialised mid-game
                second = driver(variant=variant, seed=seed)   # a fresh toolset, as after a restart
                second.restore(saved)
                texts += [await second.call(c.name, c.arguments) for c in calls[cut:]]
                assert texts == ref_texts, (variant, seed, cut)
                trace = await score_state(make_task(variant, seed), second.state)
                assert trace.reward == ref_trace.reward
                assert trace.metrics == ref_trace.metrics
                assert second.state == ref.state


async def test_non_finite_arguments_survive_the_json_state(driver):
    d = driver(seed=3)
    out = await d.call("propose_terms", {"wholesale_price": float("nan"), "listing_fee": 0, "revenue_share": 0})
    assert "finite" in json.loads(out)["error"]
    assert math.isnan(d.state.calls[0].arguments["wholesale_price"])
    trace = await score_state(make_task("one-deal", 3), d.state)
    assert trace.metrics["tool_errors"] == 1.0
