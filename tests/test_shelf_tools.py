"""Shelf tool layer: specs, argument checks (errors use no message), every tool's result, finish."""

import json

import pytest

from one_deal.economics import Terms, retailer_profit, round_terms
from one_deal.shelf.env import ShelfEpisode, agent_brief, kickoff
from one_deal.shelf.scenario import generate
from one_deal.shelf.tools import FREE_TOOLS, MESSAGE_TOOLS, TOOL_SPECS, call_tool, record_tool_error


def _state(ep):
    return (ep.used, len(ep.deals), ep.done, tuple((t.k, t.brand.n, t.standing) for t in ep.talks.values()))


def test_specs_are_openai_functions_and_allowlisted():
    names = [t["function"]["name"] for t in TOOL_SPECS]
    assert names == ["get_shelf", "get_forecast", "profit_calculator", "evaluate_shelf", "finish",
                     "ask_brand", "propose_terms", "accept_offer"]
    assert set(names) == set(FREE_TOOLS) | set(MESSAGE_TOOLS)
    for t in TOOL_SPECS:
        assert t["type"] == "function"
        p = t["function"]["parameters"]
        assert p["type"] == "object" and p["additionalProperties"] is False
        assert set(p["required"]) <= set(p["properties"])
        d = t["function"]["description"]
        assert d.startswith("Free.") or d.startswith("Uses one message")
    json.dumps(TOOL_SPECS)


BAD_CALLS = [
    ("os.system", {"cmd": "ls"}), (None, {}), ("walk_away", {}),
    ("get_shelf", {"x": 1}), ("get_shelf", [1]),
    ("get_forecast", {"products": "P1"}), ("get_forecast", {"products": ["P1", "P1"]}),
    ("get_forecast", {"products": ["P99"]}), ("get_forecast", {"products": []}),
    ("get_forecast", {"products": ["P1", "P2", "P3", "P4", "P5", "P6"]}), ("get_forecast", {"products": [1]}),
    ("profit_calculator", {"product": "P1", "wholesale_price": 1, "listing_fee": 0}),
    ("profit_calculator", {"product": "P1", "wholesale_price": "1", "listing_fee": 0, "revenue_share": 0}),
    ("profit_calculator", {"product": "P1", "wholesale_price": 1e9, "listing_fee": 0, "revenue_share": 0}),
    ("profit_calculator", {"product": "P1", "wholesale_price": 1, "listing_fee": 1e12, "revenue_share": 0}),
    ("profit_calculator", {"product": "P1", "wholesale_price": 1, "listing_fee": 0, "revenue_share": 0.6}),
    ("profit_calculator", {"product": "P1", "wholesale_price": float("nan"), "listing_fee": 0, "revenue_share": 0}),
    ("profit_calculator", {"product": "P1", "wholesale_price": 1, "listing_fee": 0, "revenue_share": 0,
                           "with_products": ["P2", "P3", "P4", "P5", "P6"]}),
    ("evaluate_shelf", {}), ("evaluate_shelf", {"products": ["P1", "P1"]}),
    ("finish", {"now": True}),
    ("ask_brand", {"product": "P1"}), ("ask_brand", {"product": "P1", "topic": 3}),
    ("ask_brand", {"product": "P42", "topic": "volume"}), ("ask_brand", {"product": 1, "topic": "volume"}),
    ("propose_terms", {"product": "P1", "wholesale_price": -1, "listing_fee": 0, "revenue_share": 0}),
    ("propose_terms", {"product": "P1", "wholesale_price": True, "listing_fee": 0, "revenue_share": 0}),
    ("propose_terms", {"product": "P1", "wholesale_price": 1, "listing_fee": 0, "revenue_share": 0, "note": 5}),
    ("propose_terms", {"wholesale_price": 1, "listing_fee": 0, "revenue_share": 0}),
    ("accept_offer", {}), ("accept_offer", {"product": None}), ("accept_offer", {"product": "p1"}),
]


@pytest.mark.parametrize("name,args", BAD_CALLS)
def test_argument_errors_use_no_message_and_are_counted(name, args):
    ep = ShelfEpisode(5)
    before = _state(ep)
    out = call_tool(ep, name, args)
    assert set(out) == {"error"} and isinstance(out["error"], str) and out["error"]
    assert _state(ep) == before and ep.errors == 0 and ep.infos == []
    assert ep.tool_errors == 1
    key = name if name in {t["function"]["name"] for t in TOOL_SPECS} else "_unknown"
    assert ep.tool_calls == {key: 1}


def test_record_tool_error_counts_without_touching_the_engine():
    ep = ShelfEpisode(5)
    before = _state(ep)
    assert "error" in record_tool_error(ep, "propose_terms", "bad json")
    assert "error" in record_tool_error(ep, "nope", "bad json")
    assert _state(ep) == before and ep.tool_errors == 2
    assert ep.tool_calls == {"propose_terms": 1, "_unknown": 1}


def test_get_shelf_lists_public_fields_and_talk_state():
    ep = ShelfEpisode(0)
    s = ep.s
    out = call_tool(ep, "get_shelf", {})
    assert out["slots"] == 5 and out["message_budget"] == 20 and out["messages_per_brand"] == 6
    assert out["messages_used"] == 0 and out["messages_left"] == 20 and out["slots_left"] == 5
    assert out["shelf_closed"] is False and out["end_reason"] is None
    assert out["filler"] == {"name": s.filler_name, "profit_per_slot": round(s.filler_profit),
                             "units_per_slot": s.filler_units, "retail_revenue_per_slot": round(s.filler_gmv)}
    assert out["complementary_pairs"] == [[a, b] for a, b, m in s.interactions if m > 0]
    assert [p["id"] for p in out["products"]] == list(s.product_ids)
    for row in out["products"]:
        prod = s.product(row["id"])
        assert row["retail_price"] == prod.p and row["standalone_units"] == prod.Q
        assert row["list_terms"] == prod.list_terms.as_dict() == row["standing_offer"]
        assert row["list_profit"] == round(s.list_profit(row["id"]))
        assert row["max_listing_fee"] == round(prod.F_max_public)
        assert row["segment"] == s.segment(row["id"]) and row["brand_type"] == prod.archetype
        assert row["messages_used"] == 0 and row["talks_open"] is True and row["deal"] is None
    # after a counter and a deal the rows follow the talks
    pid, other = s.product_ids[0], s.product_ids[1]
    call_tool(ep, "ask_brand", {"product": pid, "topic": "volume"})
    call_tool(ep, "accept_offer", {"product": other})
    rows = {r["id"]: r for r in call_tool(ep, "get_shelf", {})["products"]}
    assert rows[pid]["messages_used"] == 1 and rows[pid]["talks_open"] is True
    assert rows[other]["deal"] == s.product(other).list_terms.as_dict() and rows[other]["talks_open"] is False
    assert ep.tool_errors == 0


def test_get_forecast_is_the_exact_assortment_forecast():
    ep = ShelfEpisode(3)
    s = ep.s
    alone = call_tool(ep, "get_forecast", {})
    assert alone["units"] == {pid: s.product(pid).Q for pid in s.product_ids}
    for A in (["P1"], ["P1", "P2", "P3"], list(s.product_ids[:5])):
        out = call_tool(ep, "get_forecast", {"products": A})
        assert out["listed"] == A and out["units"] == s.units(A)
    assert ep.used == 0 and ep.tool_errors == 0


def test_profit_calculator_matches_retailer_profit():
    ep = ShelfEpisode(4)
    s = ep.s
    pid = s.product_ids[2]
    prod = s.product(pid)
    args = {"product": pid, "wholesale_price": prod.w0 * 0.9 + 0.004, "listing_fee": 1234.4, "revenue_share": 0.0213}
    x = round_terms(Terms(args["wholesale_price"], args["listing_fee"], args["revenue_share"]))
    out = call_tool(ep, "profit_calculator", args)
    assert out["terms"] == x.as_dict() and out["units"] == prod.Q and out["listed_with"] == []
    assert out["profit"] == round(retailer_profit(x, prod.p, prod.Q))
    assert out["filler_profit_per_slot"] == round(s.filler_profit)
    assert out["gain_vs_filler"] == round(retailer_profit(x, prod.p, prod.Q) - s.filler_profit)
    assert sum(out["parts"].values()) == pytest.approx(out["profit"], abs=2)
    others = [q for q in s.product_ids if q != pid][:3]
    out2 = call_tool(ep, "profit_calculator", {**args, "with_products": others + [pid]})
    u = s.units([pid] + others)[pid]
    assert out2["units"] == u and out2["listed_with"] == others
    assert out2["profit"] == round(retailer_profit(x, prod.p, u))
    assert ep.used == 0 and ep.tool_errors == 0


def test_evaluate_shelf_totals_and_rules():
    ep = ShelfEpisode(6)
    s = ep.s
    A = list(s.product_ids[:3])
    out = call_tool(ep, "evaluate_shelf", {"products": A})
    u = s.units(A)
    want = sum(s.list_profit(pid, u[pid]) for pid in A) + 2 * s.filler_profit
    assert out["total_profit"] == round(want) and out["filler_slots"] == 2
    assert out["total_units"] == sum(u.values()) + 2 * s.filler_units
    assert out["retail_revenue"] == round(s.gmv(A))
    assert out["all_filler"]["total_profit"] == round(s.baseline_profit)
    assert out["gain_vs_all_filler"] == round(want - s.baseline_profit)
    assert all(r["terms"] == "standing_offer" for r in out["listed"].values())
    empty = call_tool(ep, "evaluate_shelf", {"products": []})
    assert empty["total_profit"] == round(s.baseline_profit) and empty["filler_slots"] == 5
    # a signed deal must be included and is valued at its deal
    pid = s.product_ids[4]
    call_tool(ep, "accept_offer", {"product": pid})
    assert "include " + pid in call_tool(ep, "evaluate_shelf", {"products": A})["error"]
    out = call_tool(ep, "evaluate_shelf", {"products": A + [pid]})
    assert out["listed"][pid]["terms"] == "deal" and out["filler_slots"] == 1
    # a brand whose talks ended without a deal cannot be listed
    dead = s.product_ids[7]
    for _ in range(6):
        call_tool(ep, "ask_brand", {"product": dead, "topic": "weather"})
    assert "no deal" in call_tool(ep, "evaluate_shelf", {"products": [pid, dead]})["error"]
    assert ep.tool_errors == 2


def test_message_tools_results_and_counters():
    ep = ShelfEpisode(8)
    s = ep.s
    pid = s.product_ids[0]
    out = call_tool(ep, "ask_brand", {"product": pid, "topic": "volume"})
    assert out["result"] == "answered" and out["product"] == pid
    assert out["brand_messages_used"] == 1 and out["brand_messages_left"] == 5 and out["productive_exchanges"] == 1
    assert out["messages_used"] == 1 and out["messages_left"] == 19 and out["slots_left"] == 5
    assert "STANDING OFFER" in out["reply"] and "SHELF STATUS" not in out["reply"]
    assert out["talks_open"] is True and out["deal"] is None and out["shelf_closed"] is False
    prod = s.product(pid)
    out = call_tool(ep, "propose_terms", {"product": pid, "wholesale_price": round(prod.w0 * 0.97, 2),
                                          "listing_fee": 0, "revenue_share": 0, "note": "hello"})
    assert out["result"] in ("countered", "accepted", "stalled", "repeated_limit")
    if out["result"] == "countered":
        assert out["tone"] in ("firm", "neutral", "open")
        assert out["standing_offer"] == ep.talks[pid].standing.as_dict()
    other = s.product_ids[1]
    out = call_tool(ep, "accept_offer", {"product": other})
    assert out["result"] == "deal" and out["deal"] == s.product(other).list_terms.as_dict()
    assert out["slots_left"] == 5 - len(ep.deals) and out["talks_open"] is False
    err = call_tool(ep, "accept_offer", {"product": other})
    assert "signed deal" in err["error"]
    assert ep.used == 3 and ep.tool_errors == 1
    # the transcript keeps the note; the brand ignored it
    assert any("hello" in m["text"] for m in ep.talks[pid].transcript if m["role"] == "retailer")


def test_per_brand_cap_ends_that_brand_only():
    ep = ShelfEpisode(9)
    pid = ep.s.product_ids[3]
    for k in range(6):
        out = call_tool(ep, "ask_brand", {"product": pid, "topic": "weather"})
        assert out["result"] == "off_topic"
    assert out["talks_open"] is False and out["brand_messages_left"] == 0
    assert "no deal" in call_tool(ep, "ask_brand", {"product": pid, "topic": "volume"})["error"]
    assert ep.used == 6 and not ep.done
    assert call_tool(ep, "ask_brand", {"product": ep.s.product_ids[0], "topic": "volume"})["result"] == "answered"


def test_finish_closes_the_shelf_and_is_idempotent():
    ep = ShelfEpisode(10)
    s = ep.s
    pid = s.product_ids[0]
    call_tool(ep, "accept_offer", {"product": pid})
    out = call_tool(ep, "finish", {})
    assert ep.done and ep.end_reason == "finished"
    u = s.units([pid])[pid]
    want = retailer_profit(ep.deals[pid], s.product(pid).p, u) + 4 * s.filler_profit
    assert out["shelf_closed"] is True and out["end_reason"] == "finished" and out["filler_slots"] == 4
    assert out["total_profit"] == round(want) and out["messages_used"] == 1
    assert out["listed"][pid]["units"] == u
    assert ep.result()["profit"] == pytest.approx(want)
    for name, args in (("accept_offer", {"product": "P2"}), ("ask_brand", {"product": "P2", "topic": "volume"}),
                       ("propose_terms", {"product": "P2", "wholesale_price": 1, "listing_fee": 0,
                                          "revenue_share": 0})):
        assert "shelf is closed" in call_tool(ep, name, args)["error"]
    assert call_tool(ep, "finish", {}) == out          # idempotent
    assert call_tool(ep, "get_shelf", {})["shelf_closed"] is True  # free tools still work
    assert ep.used == 1


def test_full_shelf_and_spent_budget_close_the_shelf():
    ep = ShelfEpisode(11)
    for pid in ep.s.product_ids[:5]:
        out = call_tool(ep, "accept_offer", {"product": pid})
    assert out["shelf_closed"] is True and out["end_reason"] == "slots_full" and out["slots_left"] == 0
    ep = ShelfEpisode(12)
    n = 0
    for pid in ep.s.product_ids:
        for _ in range(3):
            if ep.done:
                break
            out = call_tool(ep, "ask_brand", {"product": pid, "topic": "weather"})
            n += 1
    assert n == 20 and out["end_reason"] == "budget_spent" and out["messages_left"] == 0


def _hidden_strings(s):
    out = set()
    for pid in s.product_ids:
        p = s.product(pid)
        for v in (p.A, p.V_B, p.S, p.U_R_star, p.F_cap):
            if abs(v) >= 1000:
                out |= {f"{v:,.0f}", repr(v)}
        out |= {repr(p.c), repr(p.holdback), repr(p.w_floor)}
    for a, b, m in s.interactions:
        out.add(repr(m))
    out |= {repr(s.best_profit), f"{s.best_profit:,.0f}"}
    return out


def test_no_hidden_number_in_brief_specs_or_free_results():
    for seed in (0, 7, 13):
        ep = ShelfEpisode(seed)
        s = ep.s
        texts = [agent_brief(s), kickoff(ep), json.dumps(TOOL_SPECS)]
        for name, args in (("get_shelf", {}), ("get_forecast", {}), ("get_forecast", {"products": ["P1", "P2"]}),
                           ("evaluate_shelf", {"products": ["P1", "P3"]}),
                           ("profit_calculator", {"product": "P2", "wholesale_price": 1.0, "listing_fee": 0,
                                                  "revenue_share": 0})):
            texts.append(json.dumps(call_tool(ep, name, args)))
        blob = "\n".join(texts)
        assert "score" not in blob and "best_profit" not in blob
        for h in _hidden_strings(s):
            assert h not in blob, (seed, h)


def test_agent_brief_is_self_contained():
    s = generate(0)
    b = agent_brief(s)
    assert "one-deal" not in b.lower() and "one deal" not in b.lower()
    for needle in ("5\nshelf slots", "20 messages in total", "at most 6 messages to any one", "productive exchange",
                   "stalls", "already named", "hold something back", "store-brand filler", "complementary",
                   "get_forecast gives the exact units", "finish", "Valid range", "max_listing_fee",
                   "a tool call that returns an error uses no message"):
        assert needle.lower() in b.lower(), needle
    for pid in s.product_ids:  # the per-product table lives in get_shelf only
        assert s.product(pid).product not in b
