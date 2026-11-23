"""Brand memory after the softening: an ordinary hard negotiation does not turn a brand cold; a deal that takes
most of its room still does, and reopens the renewal; repeated deep squeezes reach list terms at high memory;
generous deals still warm; effects still grow with the scenario's memory strength."""

import dataclasses
import statistics

import pytest

from one_deal.season import brand as B
from one_deal.season import planner as PL
from one_deal.season.env import SeasonEpisode
from one_deal.season.scenario import generate
from one_deal.season.strategies import make_player, squeeze


def scen(seed, strength):
    return dataclasses.replace(generate(seed), memory_strength=strength, _cache={})


def advance_to_review(ep, j):
    """Order the house mid each period until review j opens (reviews that open are not played here)."""
    while ep.phase != "done" and not (ep.phase == "review" and ep.review == j):
        if ep.phase == "review":
            ep.close_review()
        else:
            ep.place_orders({pid: min(ep.s.product(pid).house_mid, ep.order_cap(pid)) for pid in ep.listed})
    return ep


def test_constants_and_reopen_numbers():
    assert B.GW_SQUEEZED == 0.35 and B.REOPEN_MAX == 0.80 and B.GW_SURPLUS_GOOD == 0.90
    # an ordinary hard deal (left 3/4 of its room): a quarter of REOPEN_MAX of the way back, no goodwill move
    assert B.reopen_share(0.75, 0.0, 1.0) == pytest.approx(0.8 * 0.25)
    assert B.reopen_share(0.75, 0.0, 2.0) == pytest.approx(2 * 0.8 * 0.25)
    # a deal that left under a third: goodwill moves too (G = -0.3 x strength at memory 1)
    assert B.reopen_share(0.2, -0.3, 1.0) == pytest.approx(0.8 * 0.8 + 0.3)


def _squeezer_sized_deal(seed, strength):
    """Review 1 with one squeezer-sized negotiation (adaptive asks, three messages). Returns (ep, pid)."""
    ep = SeasonEpisode(scen(seed, strength))
    pid = max(ep.s.product_ids, key=lambda q: (not ep.s.product(q).launch, ep.s.product(q).house_mid))
    squeeze(ep, pid, 3, ep.s.product(pid).house_mid)
    ep.close_review()
    return ep, pid


def test_an_ordinary_squeezer_deal_does_not_make_the_brand_cold_at_memory_one():
    found = 0
    for seed in range(12):
        ep, pid = _squeezer_sized_deal(seed, 1.0)
        c = ep.contracts[0] if ep.contracts and ep.contracts[0].pid == pid else None
        if c is None or not (0.4 < c.surplus_share < 0.9):
            continue
        found += 1
        advance_to_review(ep, 2)
        m, tk = ep.mem[pid], ep.talks[pid]
        assert m.G == 0.0 and tk.G > B.GW_COOL                      # no goodwill move at all
        assert tk.reopen == pytest.approx(B.reopen_share(c.surplus_share, 0.0, 1.0))
        assert tk.reopen < 0.8 * 0.6 + 1e-9 and tk.opening != tk.list_terms
        first = ep.step_action(pid, {"action": "propose", "wholesale_price": c.terms.w, "listing_fee": 0,
                                     "revenue_share": 0.0})
        assert first.info["kind"] != "cold"
    assert found >= 4


def test_squeezer_cold_and_reopening_rates_at_high_memory():
    cold = reopen = n = 0
    for seed in range(10000, 10030):
        sc = scen(seed, 2.0)                                         # the strongest memory the regime allows
        snaps = {}

        class Peek(SeasonEpisode):
            def _open_review(self):
                super()._open_review()
                if self.review == 2:
                    snaps.update({p: (self.mem[p].G, tk.reopen) for p, tk in self.talks.items() if tk.renewal})
        make_player("squeezer")(Peek(sc))
        for G, r in snaps.values():
            n += 1
            cold += G <= B.GW_COOL
            reopen += r
    assert n > 40
    assert cold / n < 0.10                                           # not the typical case even at memory 2
    assert reopen / n < 0.5


def _deep_deal(ep, pid, msgs=4):
    """Take most of what the brand could give: the planner's deal at the allowance after `msgs` messages (4 messages
    leave the brand about a fifth of its room on this seed)."""
    D = float(sum(ep.s.realised_demand([pid], ep.t + i)[pid] for i in range(2)))
    PL.negotiate(ep, pid, msgs, D)


def test_a_deal_that_takes_most_of_the_room_still_cools_and_reopens():
    ep = SeasonEpisode(scen(0, 1.0))
    pid = "P8"
    _deep_deal(ep, pid)
    deal_s = ep.review_deals[pid].surplus_share
    assert deal_s < 1 / 3
    ep.close_review()
    advance_to_review(ep, 2)
    tk = ep.talks[pid]
    assert ep.mem[pid].G <= B.GW_COOL and tk.reopen > 0.6
    first = ep.step_action(pid, {"action": "propose", "wholesale_price": round(0.98 * tk.opening.w, 2),
                                 "listing_fee": 0, "revenue_share": 0.0})
    assert first.info["kind"] == "cold"
    assert ep.mem[pid].events[0][1] == "squeezed"


def test_two_deep_squeezes_in_a_row_reach_list_terms():
    pid = "P8"
    for strength in (1.0, 2.0):
        ep = SeasonEpisode(scen(0, strength))
        _deep_deal(ep, pid)
        ep.close_review()
        advance_to_review(ep, 2)
        one = ep.talks[pid]
        if strength == 1.0:     # one deep deal at memory 1: most of the way back, not all of it
            assert 0.8 < one.reopen < 1.0 and one.opening != one.list_terms
        for q in list(ep.renewal_offers()):
            if q != pid:
                ep.step_action(q, {"action": "no_renew"})
        _deep_deal(ep, pid, msgs=6)                                   # squeeze the renewal again, to the allowance
        assert ep.review_deals[pid].surplus_share <= B.GW_SQUEEZED
        ep.close_review()
        advance_to_review(ep, 3)
        t3 = ep.talks[pid]
        assert ep.mem[pid].G <= -0.6 and t3.reopen == pytest.approx(B.REOPEN_CAP)
        assert t3.opening == t3.list_terms                            # back at full list terms
    # at weak memory two deep squeezes are not enough
    ep = SeasonEpisode(scen(0, 0.5))
    _deep_deal(ep, pid)
    ep.close_review()
    advance_to_review(ep, 2)
    for q in list(ep.renewal_offers()):
        if q != pid:
            ep.step_action(q, {"action": "no_renew"})
    _deep_deal(ep, pid, msgs=6)
    ep.close_review()
    advance_to_review(ep, 3)
    assert ep.talks[pid].reopen < 1.0 and ep.talks[pid].opening != ep.talks[pid].list_terms


def test_effects_grow_with_memory_strength_and_generous_deals_warm():
    reopen, goodwill = [], []
    for strength in (0.5, 1.0, 2.0):
        ep = SeasonEpisode(scen(0, strength))
        _deep_deal(ep, "P8")
        ep.close_review()
        advance_to_review(ep, 2)
        reopen.append(ep.talks["P8"].reopen)
        goodwill.append(ep.mem["P8"].G)
    assert reopen[0] < reopen[1] <= reopen[2] and goodwill[0] > goodwill[1] > goodwill[2]
    warm = []
    for strength in (0.5, 1.0, 2.0):
        ep = SeasonEpisode(scen(0, strength))
        ep.step_action("P8", {"action": "accept"})                   # list terms: the brand keeps all its room
        ep.close_review()
        advance_to_review(ep, 2)
        warm.append(ep.mem["P8"].G)
        assert ep.talks["P8"].reopen == 0.0
    assert warm == [pytest.approx(0.15), pytest.approx(0.3), pytest.approx(0.6)]
    assert B.goodwill_bucket(warm[1]) == "warm"
