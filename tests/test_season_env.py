"""SeasonEpisode: phase machine, messages, stock, settlement, memory and accounting."""

import math
import random

import pytest

from one_deal.season import brand as B
from one_deal.season.baselines import ALL_PLAYERS, list_terms_top5, propose, simple_haggler
from one_deal.season.brand import STerms
from one_deal.season.env import SeasonEpisode
from one_deal.season.scenario import (CYCLE, HOLDING_RATE, K_REVIEW, LIQUIDATION, MESSAGE_POOL, PERIODS,
                                      SLOTS, generate)

ACCEPT = {"action": "accept"}
OFF = {"action": "ask", "topic": "weather"}


def sign(ep, pids):
    for pid in pids:
        assert ep.step_action(pid, ACCEPT).info["deal"] is not None


def to_review(ep, orders=None):
    """Play order phases (with `orders`, default none) until the next review or the end."""
    while ep.phase == "orders":
        ep.place_orders(orders(ep) if callable(orders) else (orders or {}))


def test_phase_machine_and_illegal_phase_actions():
    ep = SeasonEpisode(0)
    assert ep.phase == "review" and ep.t == 1 and ep.review == 1
    r = ep.place_orders({})
    assert "error" in r and ep.phase == "review" and ep.t == 1
    sign(ep, ["P1"])
    ep.close_review()
    assert ep.phase == "orders"
    assert "error" in ep.close_review()
    res = ep.step_action("P2", ACCEPT)
    assert res.info["kind"] == "error" and "no review" in res.info["error"] and "P2" not in ep.listed
    ep.place_orders({"P1": 10})
    assert ep.t == 2 and ep.phase == "orders"
    ep.place_orders({})
    assert ep.t == 3 and ep.phase == "review" and ep.review == 2
    ep.close_review()
    for t in (3, 4):
        ep.place_orders({})
    assert ep.review == 3 and ep.phase == "review"
    ep.close_review()
    ep.place_orders({})
    ep.place_orders({})
    assert ep.phase == "done" and ep.t == PERIODS + 1
    assert "error" in ep.place_orders({}) and "error" in ep.close_review()
    assert ep.step_action("P1", ACCEPT).info["kind"] == "error"


def test_invalid_actions_change_nothing_and_use_no_message():
    ep = SeasonEpisode(1)
    bad = [("P99", ACCEPT), ("P1", {"action": "walk_away"}), ("P1", {"action": "propose"}),
           ("P1", {"action": "propose", "wholesale_price": "1", "listing_fee": 0, "revenue_share": 0}),
           ("P1", {"action": "propose", "wholesale_price": 1, "listing_fee": 0, "revenue_share": 0,
                   "unsold_credit": 1.5}),
           ("P1", {"action": "propose", "wholesale_price": 1e9, "listing_fee": 0, "revenue_share": 0}),
           ("P1", {"action": "propose", "wholesale_price": math.nan, "listing_fee": 0, "revenue_share": 0}),
           ("P1", {"action": "no_renew"}), ("P1", "accept"), (3, ACCEPT)]
    for pid, a in bad:
        res = ep.step_action(pid, a)
        assert res.info["kind"] == "error", (pid, a)
    assert ep.pool_used == 0 and ep.errors == len(bad) and not ep.review_deals
    assert all(tk.k == 0 and tk.n == 0 for tk in ep.talks.values())
    sign(ep, ["P1"])
    ep.close_review()
    for orders in ({"P2": 5}, {"P1": -1}, {"P1": 1.5}, {"P1": True}, {"P1": 10 ** 9}, [1]):
        assert "error" in ep.place_orders(orders)
    assert ep.t == 1 and ep.stock() == {"P1": 0}
    assert "error" not in ep.place_orders({"P1": 3.0})  # whole float is fine


def test_unsold_credit_defaults_to_zero():
    ep = SeasonEpisode(2)
    w0 = ep.s.product("P1").w0
    res = ep.step_action("P1", {"action": "propose", "wholesale_price": w0, "listing_fee": 1, "revenue_share": 0})
    assert res.info["proposal"]["unsold_credit"] == 0.0


def test_message_pool_and_per_brand_cap_across_reviews():
    ep = SeasonEpisode(3)
    pids = ep.s.product_ids
    for k in range(1, K_REVIEW + 1):
        res = ep.step_action("P1", OFF)
        assert res.info["brand_messages_used"] == k
    assert ep.talks["P1"].done and ep.pool_used == K_REVIEW
    res = ep.step_action("P1", OFF)
    assert res.info["kind"] == "error" and ep.pool_used == K_REVIEW
    reserve = 4                                  # leave a few messages for review 2
    spent = K_REVIEW
    for pid in pids[1:]:
        for _ in range(K_REVIEW):
            if spent >= MESSAGE_POOL - reserve:
                break
            ep.step_action(pid, OFF)
            spent += 1
    assert ep.pool_used == MESSAGE_POOL - reserve and ep.messages_by_review[1] == MESSAGE_POOL - reserve
    ep.close_review()
    to_review(ep)
    for pid in pids[:6]:  # the per-brand cap resets each review, the pool does not
        if ep.pool_left == 0:
            break
        ep.step_action(pid, OFF)
    assert ep.pool_used == MESSAGE_POOL and ep.messages_by_review[2] == reserve
    res = ep.step_action(pids[7], OFF)
    assert res.info["kind"] == "error" and "pool" in res.info["error"]
    res = ep.step_action(pids[7], ACCEPT)  # free accept still works with the pool spent
    assert res.info["deal"] is not None and ep.pool_used == MESSAGE_POOL


def test_free_accept_and_slot_limit():
    ep = SeasonEpisode(4)
    sign(ep, ep.s.product_ids[:SLOTS])
    assert ep.pool_used == 0
    res = ep.step_action(ep.s.product_ids[SLOTS], ACCEPT)
    assert res.info["kind"] == "error" and "slots" in res.info["error"]
    w0 = ep.s.product("P6").w0
    res = ep.step_action("P6", {"action": "propose", "wholesale_price": w0, "listing_fee": 0, "revenue_share": 0})
    assert res.info["kind"] == "error" and ep.pool_used == 0
    ep.close_review()
    assert set(ep.listed) == set(ep.s.product_ids[:SLOTS])
    assert all(c.terms == STerms(ep.s.product(c.pid).w0, 0.0, 0.0, 0.0) for c in ep.listed.values())


def test_same_noise_whatever_the_player_does():
    s = generate(5)
    demand = {}
    for orders in ({"P1": 0, "P2": 0}, {"P1": 10 ** 3, "P2": 5}):
        ep = SeasonEpisode(s)
        sign(ep, ["P1", "P2"])
        ep.close_review()
        ep.place_orders({k: min(v, ep.order_cap(k)) for k, v in orders.items()})
        demand[str(orders)] = ep.periods[0]["products"]
    a, b = demand.values()
    assert {k: v["demand"] for k, v in a.items()} == {k: v["demand"] for k, v in b.items()}
    assert {k: v["demand"] for k, v in a.items()} == s.realised_demand(["P1", "P2"], 1)


def test_censoring_and_sold_out_flag():
    s = generate(6)
    ep = SeasonEpisode(s)
    sign(ep, ["P1"])
    ep.close_review()
    d = s.realised_demand(["P1"], 1)["P1"]
    obs = ep.place_orders({"P1": d // 2})
    x = obs["sales"]["P1"]
    assert x["sold"] == d // 2 and x["sold_out"] and x["stock_left"] == 0
    assert "demand" not in x and ep.periods[0]["products"]["P1"]["lost"] == d - d // 2
    d2 = s.realised_demand(["P1"], 2)["P1"]
    obs = ep.place_orders({"P1": d2 + 7})
    assert obs["sales"]["P1"]["sold"] == d2 and not obs["sales"]["P1"]["sold_out"]
    assert obs["sales"]["P1"]["stock_left"] == 7


def test_stock_carry_holding_and_settlement_arithmetic():
    s = generate(7)
    ep = SeasonEpisode(s)
    w0 = s.product("P1").w0
    sign(ep, ["P1"])
    ep.close_review()
    d1 = s.realised_demand(["P1"], 1)["P1"]
    ep.place_orders({"P1": d1 + 100})
    assert ep.stock()["P1"] == 100
    d2 = s.realised_demand(["P1"], 2)["P1"]
    ep.place_orders({"P1": d2})          # 100 carried in, sells FIFO, 100 left at the end
    L2 = ep.ledger[2]["P1"]
    assert L2["holding_cost"] == pytest.approx(100 * w0 * HOLDING_RATE)
    assert ep.stock()["P1"] == 100
    ep.step_action("P1", {"action": "no_renew"})
    ep.close_review()                    # listing ends: settled at w*(b + (1-b)L) with b = 0
    assert ep.lots["P1"] == [] and "P1" not in ep.listed
    st = ep.settlements[-1]
    assert st["units"] == 100 and st["recovery"] == pytest.approx(100 * w0 * LIQUIDATION)
    assert st["write_off"] == pytest.approx(100 * w0 * (1 - LIQUIDATION))
    assert L2["settlement_recovery"] == pytest.approx(100 * w0 * LIQUIDATION)


def test_settlement_with_unsold_credit():
    s = generate(8)
    ep = SeasonEpisode(s)
    sign(ep, ["P1"])
    ep.close_review()
    c = ep.listed["P1"]
    c.terms = STerms(c.terms.w, 0.0, 0.0, 0.40)   # white-box: give the contract a 40% credit
    ep.place_orders({"P1": s.realised_demand(["P1"], 1)["P1"] + 50})
    ep.place_orders({"P1": 0})
    left = ep.stock()["P1"]
    to_review(ep)
    ep.step_action("P1", {"action": "no_renew"})
    ep.close_review()
    st = ep.settlements[-1]
    w = c.terms.w
    assert st["recovery"] == pytest.approx(left * w * (0.40 + 0.60 * LIQUIDATION))
    assert st["brand_credit"] == pytest.approx(left * w * 0.40)


def _random_player(rng):
    def play(ep):
        while ep.phase != "done":
            if ep.phase == "review":
                for pid in rng.sample(ep.s.product_ids, rng.randint(0, 7)):
                    p = ep.s.product(pid)
                    kind = rng.random()
                    if kind < 0.4:
                        a = ACCEPT
                    elif kind < 0.5 and ep.talks[pid].renewal:
                        a = {"action": "no_renew"}
                    else:
                        a = propose(STerms(round(rng.uniform(0.5, 1.0) * p.w0, 2),
                                           float(rng.randint(0, int(p.F_max_public))), round(rng.uniform(0, 0.2), 3),
                                           round(rng.choice([0, 0.25, 0.5, 1.0]), 2)))
                    ep.step_action(pid, a)
                ep.close_review()
            else:
                ep.place_orders({pid: rng.randint(0, ep.order_cap(pid)) for pid in ep.listed})
        return ep
    return play


def test_recovery_never_exceeds_cost_and_accounting_adds_up():
    rng = random.Random(0)
    for seed in range(40):
        s = generate(seed)
        ep = _random_player(rng)(SeasonEpisode(s))
        for st in ep.settlements:
            assert st["recovery"] <= st["paid"] + 1e-6
        r = ep.result(score=False)
        # independent recomputation of the season profit from the period records and contracts
        tot = 0.0
        for rec in ep.periods:
            t = rec["period"]
            for pid, d in rec["products"].items():
                c = next(c for c in ep.contracts if c.pid == pid and c.start <= t < c.start + CYCLE)
                p = s.product(pid)
                tot += d["sold"] * p.p * (1 + c.terms.r) - d["ordered"] * c.terms.w
            tot += rec["filler_slots"] * s.filler_profit
        tot += sum(c.terms.F - c.fee_refund for c in ep.contracts)
        tot += sum(x["recovery"] for x in ep.settlements)
        tot -= r["holding_cost"]
        assert r["profit"] == pytest.approx(tot, rel=1e-9, abs=1e-6)
        assert sum(p["profit"] for p in r["per_period"]) == pytest.approx(r["profit"])
        assert (sum(p["profit"] for p in r["per_product"].values()) + r["filler_profit"]
                == pytest.approx(r["profit"]))
        assert ep.stock() == {} or all(v == 0 for v in ep.stock().values())


def test_listing_fee_is_earned_by_stocking():
    from one_deal.season.scenario import FEE_EARN_SHARE
    s = generate(19)
    for share, want in ((0.0, 0.0), (0.5, 0.5), (2.0, 1.0)):
        ep = SeasonEpisode(s)
        ep.step_action("P1", ACCEPT)
        c = ep.review_deals["P1"]
        c.terms = STerms(c.terms.w, 1000.0, 0.0, 0.0)   # white-box: a $1,000 fee
        ep.close_review()
        q = int(round(share * FEE_EARN_SHARE * c.Qc))
        ep.place_orders({"P1": min(q, ep.order_cap("P1"))})
        ep.place_orders({})
        if q <= ep.order_cap("P1"):
            assert c.fee_refund == pytest.approx(1000.0 * (1 - want), abs=1.0)
        assert ep.ledger[1]["P1"]["listing_fee"] == 1000.0
        assert ep.ledger[2]["P1"]["listing_fee"] == pytest.approx(-c.fee_refund)
        assert ep.periods[1]["products"]["P1"]["fee_refund"] == pytest.approx(c.fee_refund)


def test_over_ordering_never_pays():
    """For a fixed contract and assortment, ordering more than demand never raises profit."""
    for seed in range(20):
        s = generate(seed)
        out = []
        for extra in (0, 200, 2000):
            ep = SeasonEpisode(s)
            sign(ep, ["P1", "P2"])
            for pid in ("P1", "P2"):
                c = ep.review_deals[pid]
                c.terms = STerms(c.terms.w, 0.0, 0.0, 0.95)   # even a 95% credit
            ep.close_review()
            for t in (1, 2):
                d = s.realised_demand(["P1", "P2"], t)
                stc = ep.stock()
                ep.place_orders({k: min(ep.order_cap(k), max(0, d[k] - stc.get(k, 0)) + extra) for k in d})
            out.append(ep.result(score=False)["profit"])
        assert out[0] >= out[1] >= out[2]


def test_renewal_offer_is_previous_terms_without_leverage():
    s = generate(9)
    ep = SeasonEpisode(s)
    sign(ep, ["P1"])
    ep.close_review()
    to_review(ep, lambda e: {"P1": 0})
    m = ep.mem["P1"]
    prev = ep.contracts[0].terms
    tk = ep.talks["P1"]
    assert tk.renewal and "P1" in ep.renewal_offers()
    want = B.round_for_brand(B.along(prev, tk.list_terms, m.tough))
    assert tk.opening == STerms(want.w, want.F, want.r, min(want.b, tk.b_cap))
    if m.tough == 0:
        assert tk.opening == prev
    assert tk.S >= tk.conc(prev) - 1e-6


def test_leverage_uses_demand_not_sales():
    """Starving a product of stock does not make its brand more flexible."""
    s = generate(10)
    res = {}
    for name, q in (("stocked", lambda e: {"P1": e.order_cap("P1")}), ("starved", lambda e: {"P1": 0})):
        ep = SeasonEpisode(s)
        sign(ep, ["P1"])
        ep.close_review()
        to_review(ep, q)
        res[name] = (ep.mem["P1"].qb, ep.mem["P1"].tough, ep.mem["P1"].flex, ep.talks["P1"].S)
    assert res["stocked"] == res["starved"]


def test_brand_forecast_moves_toward_demand_rate():
    s = generate(11)
    ep = SeasonEpisode(s)
    qb0 = ep.mem["P2"].qb
    sign(ep, ["P2"])
    ep.close_review()
    to_review(ep)
    rate = sum(r["products"]["P2"]["demand"] for r in ep.periods) / 2
    assert ep.mem["P2"].qb == pytest.approx(qb0 + B.FORECAST_LEARN * (rate - qb0))
    t, f = B.leverage(s.product("P2"), rate)
    assert (ep.mem["P2"].tough, ep.mem["P2"].flex) == (t, f)


def test_goodwill_updates_generous_drop_and_returns():
    s = generate(12)
    ep = SeasonEpisode(s)
    M = s.memory_strength                # goodwill moves scale with the scenario's memory strength
    sign(ep, ["P1", "P2"])               # list terms leave the brand all its room: generous
    ep.close_review()
    to_review(ep)
    assert ep.mem["P1"].G == pytest.approx(B.GW_STEP * M) and ep.mem["P2"].G == pytest.approx(B.GW_STEP * M)
    assert ep.mem["P3"].G == 0.0
    ep.step_action("P1", {"action": "no_renew"})
    ep.step_action("P2", ACCEPT)
    ep.close_review()
    assert ep.mem["P1"].G == pytest.approx(max(-1.0, (B.GW_STEP - B.GW_DROP) * M))
    assert ep.mem["P1"].events[-1][1] == "dropped"
    # heavy returns: a big credit and a big leftover
    c = ep.listed["P2"]
    c.terms = STerms(c.terms.w, c.terms.F, c.terms.r, 0.5)
    ep.place_orders({"P2": ep.order_cap("P2")})
    ep.place_orders({"P2": ep.order_cap("P2")})
    G_before = ep.mem["P2"].G
    ep.close_review()                    # P2 not renewed (unresolved): dropped and heavy returns
    whats = [e[1] for e in ep.mem["P2"].events]
    assert "dropped" in whats and "heavy_returns" in whats
    assert ep.mem["P2"].G == pytest.approx(max(-1.0, G_before - (B.GW_DROP + B.GW_RETURNS) * M))


def test_squeezed_deal_lowers_goodwill():
    s = generate(13)
    ep = SeasonEpisode(s)
    ep.step_action("P1", ACCEPT)
    c = ep.review_deals["P1"]
    c.surplus_share = 0.05               # white-box: a deal that left the brand almost nothing
    ep.close_review()
    to_review(ep)
    assert ep.mem["P1"].G == pytest.approx(-B.GW_STEP * s.memory_strength)


def test_unlisted_drift_follows_appeal_trend():
    s = generate(14)
    ep = SeasonEpisode(s)
    ep.close_review()
    to_review(ep)
    ep.close_review()
    to_review(ep)
    for pid in s.product_ids:
        rho = s.product(pid).trend
        d = ep.mem[pid].drift
        if rho > B.UNLISTED_TREND:
            assert d == pytest.approx(2 * B.UNLISTED_DRIFT)
        elif rho < -B.UNLISTED_TREND:
            assert d == pytest.approx(-2 * B.UNLISTED_DRIFT)
        else:
            assert d == 0.0


def test_search_nulls_and_history_length():
    s = generate(15)
    ep = SeasonEpisode(s)
    assert len(ep.search_history("P1")) == 6 and all(e["null"] for e in ep.search_history("P1"))
    sign(ep, ["P1"])
    ep.close_review()
    obs = ep.place_orders({"P1": 10})
    assert not obs["searches"]["P1"]["null"] and obs["searches"]["P2"]["null"]
    h = ep.search_history("P1")
    assert len(h) == 7 and h[-1]["t"] == 1 and not h[-1]["null"]
    assert h[-1]["searches"] == s.search_product[0][6]
    assert len(ep.segment_search_history(s.segment_names[0])) == 7


def test_determinism_and_result_fields():
    a = simple_haggler(SeasonEpisode(16)).result()
    b = simple_haggler(SeasonEpisode(16)).result()
    assert a == b
    for k in ("profit", "zero_point", "profit_over_zero", "per_period", "per_product", "units",
              "retail_revenue", "coverage", "lost_sales", "leftover_units", "write_off",
              "messages_by_review", "goodwill_path", "deals"):
        assert k in a
    assert len(a["per_period"]) == PERIODS and set(a["per_product"]) == set(generate(16).product_ids)
    assert 0.0 <= a["coverage"] <= 1.0
    assert all(len(path) == 4 for path in a["goodwill_path"].values())
    for d in a["deals"]:
        assert set(d["terms"]) == {"wholesale_price", "listing_fee", "revenue_share", "unsold_credit"}
        assert "brand_surplus_share" in d and "brand_profit_realised" in d


def test_do_nothing_scores_zero_point_and_all_players_finish():
    for seed in range(5):
        for name, fn in ALL_PLAYERS.items():
            r = fn(SeasonEpisode(seed)).result(score=False)
            assert r["finished"], name
            if name == "do_nothing":
                assert r["profit"] == pytest.approx(r["zero_point"]) and r["messages_used"] == 0
            assert r["messages_used"] <= MESSAGE_POOL


def test_list_terms_top5_signs_top_mids_and_renews():
    s = generate(17)
    ep = list_terms_top5(SeasonEpisode(s))
    mids = sorted(s.product_ids, key=lambda q: (-s.product(q).house_mid, q))[:SLOTS]
    r = ep.result(score=False)
    assert r["messages_used"] == 0
    assert {d["pid"] for d in r["deals"] if d["review"] == 1} == set(mids)
    assert len(r["deals"]) == 3 * SLOTS


def test_public_view_hides_the_truth():
    ep = SeasonEpisode(18)
    pub = repr(ep.public())
    for key in ("appeal", "'trend'", "kind", "b_cap", "kappa", "holdback", "search_ratio", "qb0",
                "walkaway"):
        assert key not in pub
    hid = ep.hidden()
    assert "products" in hid and "brands" in hid and "talks" in hid


# ---------------------------------------------------------------- build 2: memory rules end to end

def _mates(seed_from=0):
    """A seed and two established products in one segment."""
    for seed in range(seed_from, seed_from + 200):
        s = generate(seed)
        for g in range(len(s.segment_names)):
            ids = [p.pid for p in s.products if p.segment == g and not p.launch]
            if len(ids) >= 2:
                return s, ids[0], ids[1]
    raise AssertionError("no seed with segment-mates")


def test_house_expected_by_hand():
    s, a, b = _mates()
    pa, pb = s.product(a), s.product(b)
    base = s.seg_base[pa.segment]
    ha, hb = pa.house_mid / (base - pa.house_mid), pb.house_mid / (base - pb.house_mid)
    alone = s.house_expected([a])[a]
    assert alone == pytest.approx(pa.house_mid)            # a product listed alone: its own house mid
    both = s.house_expected([a, b])
    assert both[a] == pytest.approx(base * ha / (1 + ha + hb))
    assert both[b] == pytest.approx(base * hb / (1 + ha + hb))
    assert both[a] < pa.house_mid and both[b] < pb.house_mid   # a segment-mate takes a share
    other = next(q for q in s.product_ids if s.product(q).segment != pa.segment)
    assert s.house_expected([a, other])[a] == pytest.approx(pa.house_mid)   # other segments do not interact


def test_leverage_measured_against_the_assortment_it_was_listed_in():
    s, a, b = _mates()
    ep = SeasonEpisode(s)
    sign(ep, [a, b])
    ep.close_review()
    to_review(ep)
    expected = s.house_expected([a, b])
    for pid in (a, b):
        rate = sum(r["products"][pid]["demand"] for r in ep.periods[-2:]) / 2
        want = B.leverage(s.product(pid), rate, expected[pid])
        assert (ep.mem[pid].tough, ep.mem[pid].flex) == want
        # the standalone comparison would read the same demand as weaker
        assert expected[pid] < s.product(pid).house_mid
        assert B.leverage(s.product(pid), expected[pid])[1] >= B.leverage(s.product(pid), expected[pid], expected[pid])[1]


def test_squeezed_listing_reopens_at_the_renewal():
    s = generate(13)
    ep = SeasonEpisode(s)
    ep.step_action("P1", ACCEPT)
    ep.review_deals["P1"].surplus_share = 0.0          # white-box: the deal left the brand none of its room
    ep.close_review()
    prev = ep.contracts[0].terms
    to_review(ep)
    assert ep.mem["P1"].last_surplus == 0.0
    tk = ep.talks["P1"]
    assert tk.renewal and tk.reopen > 0
    offer = ep.renewal_offers()["P1"]
    assert offer["wholesale_price"] >= prev.w and tk.conc(tk.opening) <= tk.conc(prev) + 1e-6
    assert tk.S >= tk.conc(prev) - 1e-6                # still willing to repeat the old deal
    ep2 = SeasonEpisode(s)
    ep2.step_action("P1", ACCEPT)                      # list terms: left it all its room
    ep2.close_review()
    to_review(ep2)
    assert ep2.talks["P1"].reopen == 0.0 and ep2.talks["P1"].opening.w <= ep2.contracts[0].terms.w + 1e-9


def test_memory_strength_regime_in_the_scenario():
    vals = [generate(i).memory_strength for i in range(60)]
    assert min(vals) < 0.5 and max(vals) > 1.5 and all(0.0 <= v <= 2.0 for v in vals)
    ep = SeasonEpisode(generate(5))
    assert all(m.strength == generate(5).memory_strength for m in ep.mem.values())
    # the regime has its own random stream: other numbers of the seed do not depend on it
    import dataclasses
    s = generate(5)
    s2 = dataclasses.replace(s, memory_strength=0.0)
    assert s2.products == s.products and s2.demand_noise == s.demand_noise
