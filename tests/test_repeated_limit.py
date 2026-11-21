"""Version 4 rule: a proposal that breaks a limit the brand has ALREADY NAMED is not engaged."""

import json
import statistics

from one_deal.baselines import propose
from one_deal.economics import Terms, best_grid_terms, concession
from one_deal.env import Episode
from one_deal.messages import TONE_T
from one_deal.scenario import generate


def _tick_past_floor(s):
    return Terms(round(s.w_floor - 0.01, 2), 0.0, 0.0)


def _usable(s):
    """Deal instance where 'one cent under the floor, price only' is in the ballpark."""
    return (s.U_R_star > s.V_R
            and concession(_tick_past_floor(s), s.p, s.Q_B, s.w0) <= s.ballpark_limit)


def test_repeat_of_named_limit_is_not_engaged():
    n = 0
    for seed in range(300):
        s = generate(seed)
        if not _usable(s):
            continue
        ep = Episode(s)
        x = _tick_past_floor(s)
        r1 = ep.step_action(propose(x))
        assert r1.info["kind"] == "counter" and r1.info["engaged"] and r1.info["violated"] == {"w": s.w_floor}
        before = r1.info["standing_offer"]
        r2 = ep.step_action(propose(x))
        assert r2.info["kind"] == "repeated_limit" and not r2.info["engaged"]
        assert r2.info["engaged_rounds"] == 1 and "Productive exchanges so far: 1." in r2.reply
        assert r2.info["standing_offer"] == before and r2.info["tone"] is None
        assert r2.info["violated"] == {} and r2.info["repeated_limits"] == ["w"]
        assert "no further along" in r2.reply and "already" in r2.reply
        assert f"${s.w_floor:.2f}" in r2.reply  # restates the named limit
        assert not any(sent in r2.reply for v in TONE_T.values() for sent in v)
        # a proposal exactly AT the named limit is not a repeat
        r3 = ep.step_action(propose(Terms(s.w_floor, 0.0, 0.0)))
        if not r3.done:
            assert r3.info["kind"] == "counter" and r3.info["engaged"]
        n += 1
    assert n > 100


def test_repeat_via_text_interface_too():
    for seed in range(300):
        s = generate(seed)
        if _usable(s):
            break
    ep = Episode(s)
    x = _tick_past_floor(s)
    msg = json.dumps({"action": "propose", "wholesale_price": x.w, "listing_fee": 0, "revenue_share": 0})
    ep.step("Opening. " + msg)
    r = ep.step("Again. " + msg)
    assert r.info["kind"] == "repeated_limit" and not r.info["engaged"]


def test_new_limit_on_a_repeat_is_named_but_not_engaged():
    n = 0
    for seed in range(400):
        s = generate(seed)
        x1 = _tick_past_floor(s)
        x2 = Terms(x1.w, s.F_cap + 1, 0.0)  # breaks the named floor AND the unnamed fee cap
        if (concession(x1, s.p, s.Q_B, s.w0) > s.ballpark_limit
                or concession(x2, s.p, s.Q_B, s.w0) > s.ballpark_limit):
            continue
        ep = Episode(s)
        ep.step_action(propose(x1))
        r = ep.step_action(propose(x2))
        assert r.info["kind"] == "repeated_limit" and not r.info["engaged"]
        assert r.info["violated"] == {"F": s.F_cap} and r.info["repeated_limits"] == ["w"]
        assert f"${s.F_cap:,.0f}" in r.reply
        assert r.info["limits_named"] == {"wholesale_price_floor": s.w_floor, "listing_fee_cap": s.F_cap}
        # now both are named: a proposal breaking only the fee cap is a repeat as well
        r = ep.step_action(propose(Terms(s.w0, s.F_cap + 1, 0.0)))
        assert r.info["kind"] == "repeated_limit" and r.info["repeated_limits"] == ["F"]
        n += 1
    assert n > 50


def test_repeat_on_last_message_is_no_deal():
    for seed in range(300):
        s = generate(seed)
        if not _usable(s):
            continue
        ep = Episode(s)
        for _ in range(s.K):
            r = ep.step_action(propose(_tick_past_floor(s)))
            if r.done:
                break
        if r.info["kind"] == "repeated_limit":
            assert ep.k == s.K and ep.deal is None and r.info["outcome"] == "no_deal"
            assert "TALKS ENDED: NO DEAL" in r.reply
            return
    raise AssertionError("no scenario reached message K on a repeat")


def test_informed_tick_past_player_no_longer_scores_near_one():
    """The README's old loophole: with hidden S, one tick past a named limit five times, then
    best_grid_terms(S). Under version 3 this scored 0.992. Now only the first of the five is
    engaged, so the final ask meets allowance(2), not S."""
    scores, n_eng = [], []
    for seed in range(1000):
        s = generate(seed)
        if not _usable(s):
            continue
        ep = Episode(s)
        for _ in range(s.K - 1):
            if ep.step_action(propose(_tick_past_floor(s))).done:
                break
        if not ep.done:
            x = best_grid_terms(s.p, s.Q, s.Q_B, s.w0, s.w_floor, s.r_cap, s.F_cap, s.S)
            ep.step_action(propose(x))
        n_eng.append(ep.brand.n)
        scores.append(ep.score())
    assert len(scores) > 300
    assert max(n_eng) == 2  # first probe + the final proposal
    assert statistics.fmean(scores) < 0.2, statistics.fmean(scores)
    assert sum(sc >= 0.95 for sc in scores) / len(scores) < 0.1
