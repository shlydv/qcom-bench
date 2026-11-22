"""The season tool layer: parity with the engine players, no hidden number in any result or the brief,
phase and input errors, message accounting, slot bound, the profit calculator, abandonment default."""

import json
import re

import pytest

from one_deal.agent import ScriptedChatClient, run_episode
from one_deal.season import tools as T
from one_deal.season.brief import agent_brief, kickoff
from one_deal.season.env import SeasonEpisode
from one_deal.season.registry import all_players
from one_deal.season.scenario import K_REVIEW, MESSAGE_POOL, SLOTS, generate
from one_deal.season.strategies import make_player

from season_adapter import ToolBackedEpisode


def call(ep, name, **args):
    return json.loads(json.dumps(T.call_tool(ep, name, args)))


# ------------------------------------------------------------------ parity

@pytest.mark.parametrize("style", ["squeezer", "relationship", "early_bettor"])
def test_tool_layer_parity_with_the_direct_engine_player(style):
    for seed in range(20):
        direct = make_player(style)(SeasonEpisode(seed)).profit()
        via = make_player(style)(ToolBackedEpisode(seed))
        assert via.phase == "done"
        assert via.result()["profit"] == direct, (style, seed)
        assert via.inner.errors == 0 and via.inner.tool_errors == 0


# ------------------------------------------------------------------ no leak

HIDDEN_KEYS = {"appeal", "trend", "kind", "search_ratio", "c", "w_floor", "r_cap", "F_cap", "b_cap", "kappa",
               "walkaway_share", "beta", "fracs", "holdback", "ballpark", "expansion_minded", "brand_forecast",
               "qb0", "memory_strength", "hit_share", "signal_sigma", "regime", "demand", "lost", "allowance",
               "goodwill", "G", "pressure", "tough", "flex", "drift", "S", "A", "V_B", "Qc", "realised_demand",
               "standalone_mean", "hidden"}


def _keys(x):
    if isinstance(x, dict):
        for k, v in x.items():
            yield str(k)
            yield from _keys(v)
    elif isinstance(x, list):
        for v in x:
            yield from _keys(v)


def _hidden_numbers(sc, ep):
    nums = {"memory_strength": sc.memory_strength, "hit_share": sc.hit_share, "signal_sigma": sc.signal_sigma}
    for pid in sc.product_ids:
        p = sc.product(pid)
        nums.update({f"{pid}.appeal": p.appeal, f"{pid}.trend": p.trend, f"{pid}.ratio": p.search_ratio,
                     f"{pid}.cost": p.c, f"{pid}.kappa": p.kappa, f"{pid}.walk": p.walkaway_share,
                     f"{pid}.beta": p.beta, f"{pid}.hold": p.holdback, f"{pid}.ballpark": p.ballpark})   # limits (w_floor, F_cap, ...) are named by the brand when broken
    for pid, m in ep.mem.items():
        for k in (m.G, m.pressure, m.tough, m.flex):
            if k:
                nums[f"{pid}.mem{k!r}"] = k
    return nums


def test_no_hidden_name_or_number_in_any_result_or_text():
    for seed in (0, 1, 2, 5):
        for style in ("squeezer", "relationship", "early_bettor", "goodwill_gamer"):
            rec = run_episode(ScriptedChatClient(style, seed, env="season"), seed, env="season", model=style,
                              max_tool_calls=10000)
            assert rec["status"] == "done"
            ep = SeasonEpisode(seed)
            sc = ep.s
            texts = [m["content"] for m in rec["messages"] if m["role"] == "tool"]
            for t in texts:
                assert not set(_keys(json.loads(t))) & HIDDEN_KEYS, t[:200]
            blob = " ".join(texts + [rec["messages"][0]["content"], rec["messages"][1]["content"]])
            replay = all_players()[style](SeasonEpisode(seed))   # memory values after the season
            for label, v in _hidden_numbers(sc, replay).items():
                for form in (repr(v), f"{v:.5f}"):
                    if len(form.replace(".", "").lstrip("-0")) >= 6:
                        assert form not in blob, (seed, style, label, form)
    # spec text: no hidden field name used as a word
    brief = agent_brief(generate(0)) + kickoff(SeasonToolEpisode0())
    for word in ("appeal", "memory_strength", "hit_share", "signal_sigma", "holdback", "ballpark", "kappa",
                 "walkaway", "w_floor", "r_cap", "F_cap", "b_cap", "allowance"):
        assert re.search(rf"\b{word}\b", brief) is None, word
    specs = json.dumps(T.TOOL_SPECS)
    assert "memory_strength" not in specs and "hit_share" not in specs


def SeasonToolEpisode0():
    return T.SeasonToolEpisode(0)


def test_order_results_never_show_demand():
    ep = T.SeasonToolEpisode(3)
    for pid in ("P1", "P2"):
        call(ep, "accept_offer", product=pid)
    call(ep, "close_review")
    res = call(ep, "place_orders", orders={"P1": 1, "P2": 1})        # sold out for sure
    assert set(res["sold"]["P1"]) and len(res["sold"]["P1"]) == 4 and res["sold"]["P1"][2] == 1
    assert res["sold"]["P1"][1] == 1                                   # sold = the stock, not the demand
    rec = call(ep, "get_records")
    assert set(rec) >= {"cols", "rows"} and "demand" not in json.dumps(rec) and "lost" not in json.dumps(rec)


def test_search_data_stops_at_the_current_period():
    ep = T.SeasonToolEpisode(1)
    r = call(ep, "get_searches")
    assert r["t"] == [-5, 0] and all(len(v) == 6 for v in r["products"].values())
    assert all(len(v) == 6 for v in r["segments"].values())
    call(ep, "accept_offer", product="P1")
    call(ep, "close_review")
    call(ep, "place_orders", orders={"P1": 100})
    r = call(ep, "get_searches", products=["P1"])
    assert r["t"] == [-5, 1] and list(r["products"]) == ["P1"] and len(r["products"]["P1"]) == 7
    assert call(ep, "get_searches", products=["P9"])["products"]["P9"] == call(ep, "get_searches")["products"]["P9"]


# ------------------------------------------------------------------ errors, accounting, slots

def _state(ep):
    return (ep.pool_used, ep.t, ep.phase, len(ep.contracts), dict(ep.messages_by_review), ep.errors,
            sorted(ep.review_deals), {pid: tk.k for pid, tk in ep.talks.items()})


def test_phase_errors_change_nothing():
    ep = T.SeasonToolEpisode(2)
    s0 = _state(ep)
    for name, args in [("place_orders", {"orders": {}}), ("place_orders", {"orders": {"P1": 5}})]:
        r = call(ep, name, **args)
        assert "error" in r and "review" in r["error"] and "close_review" in r["error"]
    assert _state(ep) == s0
    call(ep, "accept_offer", product="P1")
    call(ep, "close_review")
    s1 = _state(ep)
    for name, args in [("ask_brand", {"product": "P2", "topic": "volume"}),
                       ("propose_terms", {"product": "P2", "wholesale_price": 1, "listing_fee": 0,
                                          "revenue_share": 0}),
                       ("accept_offer", {"product": "P2"}), ("no_renew", {"product": "P1"}),
                       ("close_review", {}), ("get_offers", {})]:
        r = call(ep, name, **args)
        assert "error" in r, name
    assert _state(ep) == s1 and ep.errors == 0
    assert ep.tool_errors == 2 + 6
    for t in range(6):
        call(ep, "place_orders", orders={"P1": 10} if t == 0 else {})
        if ep.phase == "review":
            call(ep, "close_review")
    assert ep.phase == "done"
    for name, args in [("place_orders", {"orders": {}}), ("close_review", {}), ("accept_offer", {"product": "P1"})]:
        assert "season is over" in call(ep, name, **args)["error"]
    assert "t" in call(ep, "get_searches") and call(ep, "get_status")["phase"] == "done"


def test_invalid_input_is_an_error_and_uses_no_message():
    ep = T.SeasonToolEpisode(4)
    s0 = _state(ep)
    bad = [
        ("propose_terms", {"product": "P99", "wholesale_price": 1, "listing_fee": 0, "revenue_share": 0}),
        ("propose_terms", {"product": 3, "wholesale_price": 1, "listing_fee": 0, "revenue_share": 0}),
        ("propose_terms", {"product": "P1", "wholesale_price": "x", "listing_fee": 0, "revenue_share": 0}),
        ("propose_terms", {"product": "P1", "wholesale_price": True, "listing_fee": 0, "revenue_share": 0}),
        ("propose_terms", {"product": "P1", "wholesale_price": -1, "listing_fee": 0, "revenue_share": 0}),
        ("propose_terms", {"product": "P1", "wholesale_price": 1e9, "listing_fee": 0, "revenue_share": 0}),
        ("propose_terms", {"product": "P1", "wholesale_price": 1, "listing_fee": 1e12, "revenue_share": 0}),
        ("propose_terms", {"product": "P1", "wholesale_price": 1, "listing_fee": 0, "revenue_share": 0.9}),
        ("propose_terms", {"product": "P1", "wholesale_price": 1, "listing_fee": 0, "revenue_share": 0,
                           "unsold_credit": 1.5}),
        ("propose_terms", {"product": "P1", "wholesale_price": 1}),
        ("propose_terms", {"product": "P1", "wholesale_price": 1, "listing_fee": 0, "revenue_share": 0, "zzz": 1}),
        ("ask_brand", {"product": "P1", "topic": 5}), ("ask_brand", {"product": "P1"}),
        ("accept_offer", {}), ("no_renew", {"product": "P1"}),           # no renewal offer in review 1
        ("nonsense", {}),
    ]
    for name, args in bad:
        r = call(ep, name, **args)
        assert "error" in r, (name, args)
    r = json.loads(json.dumps(T.call_tool(ep, "get_status", [1])))
    assert "error" in r
    assert _state(ep) == s0 and ep.errors == 0
    assert ep.tool_errors == len(bad) + 1
    assert ep.tool_calls["_unknown"] == 1
    assert T.record_tool_error(ep, "propose_terms", "bad json") == {"error": "bad json"}
    # order input errors
    call(ep, "accept_offer", product="P1")
    call(ep, "close_review")
    s1 = _state(ep)
    cap = ep.order_cap("P1")
    for orders in ({"P2": 5}, {"P1": 1.5}, {"P1": -1}, {"P1": cap + 1}, {"P1": True}, {"P1": "5"}, [1], {"P1": None}):
        assert "error" in call(ep, "place_orders", orders=orders), orders
    assert _state(ep) == s1
    assert call(ep, "place_orders", orders={"P1": 2.0})["sold"]["P1"][0] == 2


def test_message_accounting_and_free_calls():
    ep = T.SeasonToolEpisode(6)
    assert call(ep, "get_status")["pool_left"] == MESSAGE_POOL
    for name, args in [("get_season", {}), ("get_status", {}), ("get_offers", {}), ("get_searches", {}),
                       ("get_history", {}), ("get_records", {}),
                       ("profit_calculator", {"product": "P1", "wholesale_price": 1, "listing_fee": 0,
                                              "revenue_share": 0, "units_per_period": 100})]:
        assert "error" not in call(ep, name, **args), name
    assert ep.pool_used == 0
    r = call(ep, "ask_brand", product="P1", topic="volume")
    assert r["pool_left"] == MESSAGE_POOL - 1 and r["brand_left"] == K_REVIEW - 1 and r["brand_cycle_units"] > 0
    r = call(ep, "propose_terms", product="P1", wholesale_price=1, listing_fee=0, revenue_share=0.0)
    assert r["pool_left"] == MESSAGE_POOL - 2 and r["result"] in ("stalled", "countered", "deal")
    before = ep.pool_used
    r = call(ep, "accept_offer", product="P2")
    assert r["result"] == "deal" and ep.pool_used == before and r["deal"] == r["standing"]
    assert ep.messages_by_review[1] == 2
    # per brand cap: the 6th message ends the talks, the 7th is an error
    for i in range(K_REVIEW - 2):
        r = call(ep, "ask_brand", product="P3", topic="weather")
    assert r["over"] is False
    r = call(ep, "propose_terms", product="P3", wholesale_price=0.5, listing_fee=0, revenue_share=0.0)
    r = call(ep, "ask_brand", product="P3", topic="volume") if not r["over"] else r
    assert "error" in call(ep, "ask_brand", product="P3", topic="volume")
    assert ep.talks["P3"].k <= K_REVIEW


def test_pool_runs_out_but_accept_stays_free_and_slots_are_bounded():
    ep = T.SeasonToolEpisode(7)
    used = 0
    for pid in ep.s.product_ids:
        for _ in range(K_REVIEW - 1):
            if ep.pool_left == 0:
                break
            call(ep, "ask_brand", product=pid, topic="weather")
            used += 1
    assert ep.pool_left == 0 and used == MESSAGE_POOL
    r = call(ep, "ask_brand", product="P10", topic="volume")
    assert "message pool is used up" in r["error"]
    for pid in ep.s.product_ids[:SLOTS]:
        assert call(ep, "accept_offer", product=pid)["result"] == "deal"
    assert call(ep, "get_status")["slots_left"] == 0
    extra = ep.s.product_ids[SLOTS]
    r = call(ep, "accept_offer", product=extra)
    assert "slots are already signed" in r["error"]
    assert "error" in call(ep, "propose_terms", product=extra, wholesale_price=1, listing_fee=0, revenue_share=0)
    # a pid with its talks over
    assert "talks with P1 are over" in call(ep, "accept_offer", product="P1")["error"]
    assert ep.errors == 0


def test_renewal_flow_and_no_renew():
    ep = T.SeasonToolEpisode(8)
    for pid in ("P1", "P2", "P3"):
        call(ep, "accept_offer", product=pid)
    call(ep, "close_review")
    call(ep, "place_orders", orders={"P1": 50, "P2": 50, "P3": 50})
    r = call(ep, "place_orders", orders={"P1": 50, "P2": 50, "P3": 50})
    assert r["next"] == "review" and set(r["renewals"]) == {"P1", "P2", "P3"} and r["review"] == 2
    off = call(ep, "get_offers")
    ren = {row[0] for row in off["rows"] if row[1]}
    assert ren == {"P1", "P2", "P3"}
    assert call(ep, "no_renew", product="P1")["noted"] is True
    assert "error" in call(ep, "accept_offer", product="P1")           # not renewed: cannot be re-signed now
    assert "error" in call(ep, "no_renew", product="P1")
    assert call(ep, "accept_offer", product="P2")["result"] == "deal"
    c = call(ep, "close_review")                                       # P3's renewal lapses
    assert set(c["listed"]) == {"P2"} and set(c["ended"]) == {"P1", "P3"}


# ------------------------------------------------------------------ the profit calculator

def test_profit_calculator_arithmetic():
    ep = T.SeasonToolEpisode(2)
    s = ep.s
    pr = s.product("P1")
    base = dict(product="P1", wholesale_price=pr.w0, listing_fee=0, revenue_share=0.0, units_per_period=1000)
    r = call(ep, "profit_calculator", **base)
    u = 1000
    assert r["profit"] == round(2 * u * (pr.p - pr.w0)) and r["left"] == 0 and r["parts"]["fee_earned"] == 1.0
    assert r["filler"] == round(2 * s.filler_profit) and r["gain"] == round(r["profit"] - r["filler"])
    # revenue share and a fee that is fully earned (orders cover 30% of 2 x house mid)
    r2 = call(ep, "profit_calculator", **{**base, "revenue_share": 0.02, "listing_fee": 500})
    assert r2["profit"] == round(2 * u * (pr.p - pr.w0) + 0.02 * pr.p * 2 * u + 500 * min(1.0, 2000 / (0.3 * 2 * pr.house_mid)))
    # ordering more than demand: leftover recovers w x (b + (1 - b) x 0.35) and the carried stock pays holding
    r3 = call(ep, "profit_calculator", **{**base, "order_per_period": 1200, "unsold_credit": 0.5})
    left = 2400 - 2000
    expect = (pr.p * 2000 - pr.w0 * 2400 - 0.015 * pr.w0 * 200 + left * pr.w0 * (0.5 + 0.5 * 0.35))
    assert r3["profit"] == round(expect) and r3["left"] == left
    # ordering below demand: lost sales, and the fee is earned only in proportion to what was ordered
    r4 = call(ep, "profit_calculator", **{**base, "order_per_period": 100, "listing_fee": 1000,
                                           "brand_cycle_units": 10000})
    assert r4["sold"] == 200 and r4["parts"]["fee_earned"] == round(200 / 3000, 3)
    assert r4["profit"] == round(pr.p * 200 - pr.w0 * 200 + 1000 * 200 / 3000)
    # the term sheet is rounded like the engine; invalid input is an error
    r5 = call(ep, "profit_calculator", **{**base, "wholesale_price": 1.004, "unsold_credit": 0.07})
    assert r5["terms"] == [1.0, 0.0, 0.0, 0.05]
    assert "error" in call(ep, "profit_calculator", **{**base, "wholesale_price": 99999})
    assert "error" in call(ep, "profit_calculator", **{k: v for k, v in base.items() if k != "units_per_period"})
    assert ep.pool_used == 0


# ------------------------------------------------------------------ abandonment default and records

def test_complete_abandoned_is_the_fixed_default():
    ep = T.SeasonToolEpisode(9)
    call(ep, "accept_offer", product="P1")
    call(ep, "close_review")
    call(ep, "place_orders", orders={"P1": 300})
    at = T.complete_abandoned(ep)
    assert at == {"phase": "orders", "t": 2, "review": 1} and ep.phase == "done"
    ref = SeasonEpisode(9)
    ref.step_action("P1", {"action": "accept"})
    ref.close_review()
    ref.place_orders({"P1": 300})
    while ref.phase != "done":
        ref.close_review() if ref.phase == "review" else ref.place_orders({})
    assert ep.profit() == ref.profit()
    # stopped inside the first review before anything: all filler (nothing signed, nothing ordered)
    ep = T.SeasonToolEpisode(9)
    assert T.complete_abandoned(ep) == {"phase": "review", "t": 1, "review": 1}
    assert ep.profit() == ep.s.zero_point
    # a signed deal that is never ordered earns nothing but pays no fee it did not earn
    ep = T.SeasonToolEpisode(9)
    call(ep, "accept_offer", product="P2")
    T.complete_abandoned(ep)
    assert ep.profit() <= ep.s.zero_point
    stats = T.season_episode_stats(ep)
    assert stats["score"] <= 0.0 + 1e-9 and stats["assortment"][0][0]["id"] == "P2"
    assert set(stats["assortment"][0][0]) == {"id", "status", "outcome"}


def test_every_tool_result_is_compact_and_small():
    biggest = 0
    for seed in range(4):
        rec = run_episode(ScriptedChatClient("squeezer", seed, env="season"), seed, env="season",
                          max_tool_calls=10000)
        for m in rec["messages"]:
            if m["role"] == "tool":
                assert '": ' not in m["content"] and '", "' not in m["content"]
                biggest = max(biggest, len(m["content"]))
    assert biggest < 2500
