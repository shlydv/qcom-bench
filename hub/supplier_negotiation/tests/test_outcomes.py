"""Abandoned vs walked away, and the reward on every kind of ending."""

import pytest

import supplier_negotiation.gold as gold
from supplier_negotiation.state import NegotiationState, RecordedCall, replay
from one_deal.env import Episode
from one_deal.scenario import generate
from one_deal.styles.env import StyledEpisode

from conftest import make_task, score_state


def first_seed(no_deal: bool, variant="one-deal"):
    for seed in range(500):
        s = generate(seed)
        if (max(s.U_R_star - s.V_R, 0.0) <= 0) == no_deal:
            return seed
    raise AssertionError("no seed found")


VARIANTS = ["one-deal", "styles"]


@pytest.mark.parametrize("variant", VARIANTS)
@pytest.mark.parametrize("no_deal", [False, True])
async def test_no_tool_calls_is_abandoned_zero(variant, no_deal):
    seed = first_seed(no_deal)
    trace = await score_state(make_task(variant, seed),
                              NegotiationState(variant=variant, seed=seed))
    assert trace.reward == 0.0
    assert trace.metrics["abandoned"] == 1.0
    assert trace.metrics["walked_away"] == 0.0
    assert trace.metrics["deal_signed"] == 0.0


@pytest.mark.parametrize("variant", VARIANTS)
async def test_only_free_calls_is_abandoned_zero(variant):
    seed = first_seed(True)
    st = NegotiationState(variant=variant, seed=seed,
                          calls=[RecordedCall(name="get_forecast"), RecordedCall(name="get_status")])
    trace = await score_state(make_task(variant, seed), st)
    assert trace.reward == 0.0 and trace.metrics["abandoned"] == 1.0


@pytest.mark.parametrize("variant", VARIANTS)
async def test_walk_away_on_a_no_deal_scenario_scores_one(variant):
    seed = first_seed(True)
    st = NegotiationState(variant=variant, seed=seed, calls=[RecordedCall(name="walk_away")])
    trace = await score_state(make_task(variant, seed), st)
    assert trace.reward == 1.0
    assert trace.metrics["walked_away"] == 1.0
    assert trace.metrics["abandoned"] == 0.0
    assert trace.metrics["deal_signed"] == 0.0
    assert trace.metrics["messages_used"] == 1.0


@pytest.mark.parametrize("variant", VARIANTS)
async def test_walk_away_on_a_deal_scenario_scores_zero_but_is_not_abandoned(variant):
    seed = first_seed(False)
    st = NegotiationState(variant=variant, seed=seed, calls=[RecordedCall(name="walk_away")])
    trace = await score_state(make_task(variant, seed), st)
    assert trace.reward == 0.0
    assert trace.metrics["walked_away"] == 1.0 and trace.metrics["abandoned"] == 0.0


@pytest.mark.parametrize("variant", VARIANTS)
async def test_rewards_come_from_episode_score(variant):
    """Finished games: the reward is Episode.score() of the same moves played directly."""
    mk = Episode if variant == "one-deal" else StyledEpisode
    for seed in range(50):
        calls = gold.scripted_calls(variant, "price_haggler", seed)
        direct = gold.players(variant)["price_haggler"](mk(seed))
        trace = await score_state(make_task(variant, seed),
                                  NegotiationState(variant=variant, seed=seed, calls=calls))
        assert trace.reward == direct.score()


async def test_signed_below_fallback_metric():
    """accept_list signs the list terms; the metric agrees with arm_compare's gain formula."""
    flags = []
    for seed in range(120):
        st = NegotiationState(variant="one-deal", seed=seed, calls=[RecordedCall(name="accept_offer")])
        trace = await score_state(make_task("one-deal", seed), st)
        ep = replay(st)
        pub = ep.s.public()
        u, p, t = pub["forecast_units"], pub["retail_price"], ep.deal.as_dict()
        arm_gain = ((p - t["wholesale_price"]) * u + t.get("revenue_share", 0) * p * u
                    + t.get("listing_fee", 0) - pub["outside_option"])
        assert trace.metrics["signed_below_fallback"] == float(arm_gain < 0)
        assert trace.metrics["deal_signed"] == 1.0
        flags.append(arm_gain < 0)
    assert any(flags) and not all(flags)  # both branches are exercised
