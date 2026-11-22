import pytest

from one_deal.economics import Terms, retailer_profit
from one_deal.env import EpisodeDone
from one_deal.shelf.baselines import propose
from one_deal.shelf.env import ShelfEpisode
from one_deal.shelf.scenario import generate

ACCEPT = {"action": "accept"}
ASK = {"action": "ask", "topic": "volume"}


def test_brief_lists_products_and_rules():
    ep = ShelfEpisode(0)
    b = ep.brief()
    for pid in ep.s.product_ids:
        assert f"  {pid} " in b
    assert "20 messages in total" in b and "at most 6 per brand" in b and "no walk_away" in b


def test_per_brand_cap_and_shared_counter():
    ep = ShelfEpisode(1)
    pid = ep.s.product_ids[0]
    for k in range(1, 7):
        res = ep.step_action(pid, {"action": "ask", "topic": "weather"})  # never engaged, never a deal
        assert res.info["brand_messages_used"] == k and res.info["shelf_messages_used"] == k
        assert f"{pid}: messages {k} of 6" in res.reply and f"messages used {k} of 20" in res.reply
    assert not ep.talks_open(pid)
    res = ep.step_action(pid, ASK)  # 7th message to this brand: error, free
    assert res.info["kind"] == "error" and ep.used == 6 and ep.talks[pid].k == 6
    assert not ep.done


def test_shared_budget_ends_episode():
    ep = ShelfEpisode(2)
    off = {"action": "ask", "topic": "weather"}
    pids = ep.s.product_ids
    sent = 0
    for pid in pids:
        for _ in range(3):
            if ep.done:
                break
            ep.step_action(pid, off)
            sent += 1
    assert sent == 20 and ep.done and ep.end_reason == "budget_spent"
    with pytest.raises(EpisodeDone):
        ep.step_action(pids[-1], off)
    r = ep.result()
    assert r["messages_used"] == 20 and r["slots_filled"] == 0 and r["score"] == 0.0


def test_last_message_deal_counts():
    ep = ShelfEpisode(3)
    off = {"action": "ask", "topic": "weather"}
    pids = ep.s.product_ids
    i = 0
    while ep.used < 19:
        pid = pids[i // 5]
        ep.step_action(pid, off)
        i += 1
    res = ep.step_action(pids[-1], ACCEPT)
    assert ep.done and ep.end_reason == "budget_spent" and ep.used == 20
    assert pids[-1] in ep.deals and res.info["deal"] is not None


def test_slot_limit():
    ep = ShelfEpisode(4)
    for pid in ep.s.product_ids[:5]:
        ep.step_action(pid, ACCEPT)
    assert ep.done and ep.end_reason == "slots_full" and len(ep.deals) == 5
    with pytest.raises(EpisodeDone):
        ep.step_action(ep.s.product_ids[5], ACCEPT)
    assert ep.result()["slots_filled"] == 5


@pytest.mark.parametrize("pid,action", [
    ("P99", ACCEPT), (None, ACCEPT), (3, ACCEPT),
    ("P1", {"action": "walk_away"}), ("P1", {"action": "bribe"}), ("P1", "accept"),
    ("P1", {"action": "propose", "wholesale_price": -1, "listing_fee": 0, "revenue_share": 0}),
    ("P1", {"action": "propose", "wholesale_price": 1e9, "listing_fee": 0, "revenue_share": 0}),
    ("P1", {"action": "propose", "wholesale_price": 1, "listing_fee": 0, "revenue_share": 0.7}),
    ("P1", {"action": "propose", "wholesale_price": float("nan"), "listing_fee": 0, "revenue_share": 0}),
    ("P1", {"action": "propose", "wholesale_price": 1, "listing_fee": 0}),
    ("P1", {"action": "ask"}),
])
def test_errors_use_no_message(pid, action):
    ep = ShelfEpisode(5)
    res = ep.step_action(pid, action)
    assert res.info["kind"] == "error" and res.info["error"]
    assert "no message used" in res.reply
    assert ep.used == 0 and ep.errors == 1 and not ep.done
    assert all(t.k == 0 and t.brand.n == 0 for t in ep.talks.values())


def test_error_after_deal_uses_no_message():
    ep = ShelfEpisode(6)
    ep.step_action("P2", ACCEPT)
    res = ep.step_action("P2", ASK)
    assert res.info["kind"] == "error" and ep.used == 1


def test_brand_replies_are_one_deal_replies():
    ep = ShelfEpisode(7)
    res = ep.step_action("P1", ASK)
    assert f"{ep.s.product('P1').Q_B:,}" in res.reply
    assert "STANDING OFFER:" in res.reply and "Productive exchanges so far: 1" in res.reply
    assert res.info["engaged"] and res.info["brand_volume"] == ep.s.product("P1").Q_B


def test_finish_idempotent_and_result_fields():
    s = generate(8)
    ep = ShelfEpisode(s)
    x = s.product("P3").list_terms
    ep.step_action("P3", propose(Terms(x.w, 0.0, 0.0)))  # list terms: accepted at once
    r1 = ep.finish()
    r2 = ep.finish()
    assert r1 == r2 and ep.end_reason == "finished"
    for key in ("profit", "baseline_profit", "best_profit", "score", "units", "gmv", "coverage",
                "slots_filled", "messages_used", "deals", "units_share", "gmv_share", "total_units"):
        assert key in r1
    d = r1["deals"]["P3"]
    for key in ("terms", "units", "profit", "deal_quality", "brand_surplus"):
        assert key in d
    assert d["units"] == s.product("P3").Q
    assert d["profit"] == pytest.approx(s.list_profit("P3"))
    assert r1["profit"] == pytest.approx(d["profit"] + 4 * s.filler_profit)
    assert 0 < d["deal_quality"] <= 1
    # list terms concede nothing: brand surplus = (A - V_B) / S = 1
    assert d["brand_surplus"] == pytest.approx(1.0)
    assert r1["coverage"] == pytest.approx(s.segment_weights[s.segment_of[2]])
    assert -1 <= r1["score"] <= 1
    assert 0 < r1["units_share"] <= 1 and 0 < r1["gmv_share"] <= 1


def test_profit_uses_final_assortment_units():
    s = generate(9)
    a, b, m = next(t for t in s.interactions if t[2] < 0)
    ep = ShelfEpisode(s)
    ep.step_action(a, ACCEPT)
    ep.step_action(b, ACCEPT)
    r = ep.finish()
    u = s.units([a, b])
    assert r["units"] == u and u[a] < s.product(a).Q
    want = sum(retailer_profit(s.product(p).list_terms, s.product(p).p, u[p]) for p in (a, b))
    assert r["profit"] == pytest.approx(want + 3 * s.filler_profit)


def test_all_filler_scores_zero():
    ep = ShelfEpisode(10)
    r = ep.finish()
    assert r["score"] == 0.0 and r["profit"] == r["baseline_profit"] and r["coverage"] == 0
