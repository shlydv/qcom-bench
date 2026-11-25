"""The toolset exposes exactly TOOL_SPECS, bad calls behave as in the existing runner, and the
model sees the same brief."""

import json

import pytest

from one_deal.agent import ScriptedChatClient, run_episode
from one_deal.env import Episode
from one_deal.styles.env import StyledEpisode
from one_deal.tools import TOOL_SPECS, call_tool

from conftest import make_task


async def test_names_descriptions_and_schemas_equal_tool_specs(driver):
    d = driver()
    listed = await d.mcp.list_tools()
    assert [t.name for t in listed] == [s["function"]["name"] for s in TOOL_SPECS]  # no extras, same order
    for tool, spec in zip(listed, TOOL_SPECS):
        fn = spec["function"]
        assert tool.name == fn["name"]
        assert tool.description == fn["description"]
        assert tool.input_schema == fn["parameters"]
        assert tool.output_schema is None


# every kind of bad call the tool layer knows, as the MCP layer would hand it over
BAD_CALLS = [
    ("get_forecast", {"x": 1}),                                           # unexpected argument
    ("get_status", {"verbose": True}),
    ("ask_brand", {}),                                                    # missing required
    ("ask_brand", {"topic": 5}),                                          # wrong type
    ("ask_brand", {"topic": None}),
    ("ask_brand", {"topic": "volume", "extra": "x"}),
    ("propose_terms", {"wholesale_price": "9.5", "listing_fee": 0, "revenue_share": 0}),   # string number
    ("propose_terms", {"wholesale_price": True, "listing_fee": 0, "revenue_share": 0}),    # bool
    ("propose_terms", {"wholesale_price": None, "listing_fee": 0, "revenue_share": 0}),
    ("propose_terms", {"wholesale_price": -1, "listing_fee": 0, "revenue_share": 0}),      # negative
    ("propose_terms", {"wholesale_price": 1e9, "listing_fee": 0, "revenue_share": 0}),     # above retail price
    ("propose_terms", {"wholesale_price": 1, "listing_fee": 1e12, "revenue_share": 0}),    # fee out of range
    ("propose_terms", {"wholesale_price": 1, "listing_fee": 0, "revenue_share": 0.9}),     # share out of range
    ("propose_terms", {"wholesale_price": 1, "listing_fee": 0}),                           # missing
    ("propose_terms", {"wholesale_price": 1, "listing_fee": 0, "revenue_share": 0, "note": 3}),
    ("profit_calculator", {"wholesale_price": "x", "listing_fee": 0, "revenue_share": 0}),
    ("profit_calculator", {"wholesale_price": 1, "listing_fee": 0, "revenue_share": 0, "note": "n"}),
    ("accept_offer", {"now": True}),
    ("walk_away", {"why": "x"}),
]


@pytest.mark.parametrize("variant", ["one-deal", "styles"])
async def test_bad_calls_get_the_runners_errors(variant, driver):
    seed = 5
    d = driver(variant=variant, seed=seed)
    ref = Episode(seed) if variant == "one-deal" else StyledEpisode(seed)
    for name, args in BAD_CALLS:
        want = json.dumps(call_tool(ref, name, args))
        got = await d.call(name, args)
        assert got == want, (name, args)
        assert "error" in json.loads(got)
    # none of them used a message or touched the engine; all were counted
    assert ref.k == 0 and ref.tool_errors == len(BAD_CALLS)
    assert len(d.state.calls) == len(BAD_CALLS)


async def test_none_arguments_are_an_empty_object(driver):
    d = driver(seed=2)
    ref = Episode(2)
    res = await d.mcp.call_tool("get_forecast", None)
    assert res.content[0].text == json.dumps(call_tool(ref, "get_forecast", None))


@pytest.mark.parametrize("variant", ["one-deal", "styles"])
async def test_calls_after_the_talks_ended_error_like_the_runner(variant, driver):
    seed = 4
    d = driver(variant=variant, seed=seed)
    ref = Episode(seed) if variant == "one-deal" else StyledEpisode(seed)
    for name, args in [("accept_offer", {}), ("ask_brand", {"topic": "volume"}), ("get_status", {}),
                       ("walk_away", {})]:
        assert await d.call(name, args) == json.dumps(call_tool(ref, name, args))


@pytest.mark.parametrize("variant", ["one-deal", "styles"])
def test_prompts_are_the_runners_brief(variant):
    """system prompt = Episode.agent_brief(), first user message = the runner's kickoff."""
    for seed in range(0, 200, 7):
        rec = run_episode(ScriptedChatClient("always_walk", seed, env=variant), seed, env=variant)
        system, user = rec["messages"][0], rec["messages"][1]
        assert (system["role"], user["role"]) == ("system", "user")
        task = make_task(variant, seed)
        assert task.data.system_prompt == system["content"]
        assert task.data.prompt == user["content"]


def test_brief_has_no_hidden_numbers_marker():
    """Sanity: the prompt is the agent brief (no forecast), not the text brief."""
    task = make_task("one-deal", 0)
    ep = Episode(0)
    assert task.data.system_prompt == ep.agent_brief()
    assert task.data.system_prompt != ep.brief()
