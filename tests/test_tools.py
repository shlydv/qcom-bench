import json
import math
import random

import pytest

from one_deal.baselines import propose
from one_deal.economics import Terms, concession, retailer_profit, round_terms
from one_deal.env import Episode
from one_deal.scenario import generate
from one_deal.tools import FREE_TOOLS, MESSAGE_TOOLS, TOOL_SPECS, call_tool


def _terms_args(w, F, r, **extra):
    return {"wholesale_price": w, "listing_fee": F, "revenue_share": r, **extra}


def _snapshot(ep):
    return (ep.k, len(ep.transcript), ep.brand.n, ep.standing, ep.done, ep.named_limits.copy())


# ------------------------------------------------------------------ specs

def test_tool_specs_format():
    json.dumps(TOOL_SPECS)
    names = [t["function"]["name"] for t in TOOL_SPECS]
    assert names == ["get_forecast", "profit_calculator", "get_status", "ask_brand", "propose_terms",
                     "accept_offer", "walk_away"]
    assert set(names) == set(FREE_TOOLS) | set(MESSAGE_TOOLS)
    for t in TOOL_SPECS:
        assert t["type"] == "function"
        f = t["function"]
        assert f["description"] and f["parameters"]["type"] == "object"
        assert set(f["parameters"]["required"]) <= set(f["parameters"]["properties"])
    for t in TOOL_SPECS:
        uses = "Uses one message" in t["function"]["description"]
        assert uses == (t["function"]["name"] in MESSAGE_TOOLS)


# ------------------------------------------------------------------ free tools

def test_get_forecast_returns_Q_and_is_free():
    for seed in range(50):
        ep = Episode(seed)
        before = _snapshot(ep)
        out = call_tool(ep, "get_forecast", {})
        assert out["forecast_units"] == ep.s.Q and out["window_weeks"] == 12 and out["note"]
        assert _snapshot(ep) == before
        json.dumps(out)


def test_profit_calculator_matches_economics():
    rng = random.Random(1)
    for seed in range(300):
        s = generate(seed)
        ep = Episode(s)
        w, F, r = rng.uniform(0, s.p), rng.uniform(0, s.F_max_public), rng.uniform(0, 0.5)
        before = _snapshot(ep)
        out = call_tool(ep, "profit_calculator", _terms_args(w, F, r))
        assert _snapshot(ep) == before
        x = round_terms(Terms(w, F, r))
        x = Terms(min(x.w, s.p), min(x.F, s.F_max_public), min(x.r, 0.5))
        u = retailer_profit(x, s.p, s.Q)
        assert out["terms"] == x.as_dict()
        assert out["profit"] == round(u)
        assert out["fallback_profit"] == round(s.V_R)
        assert out["gain_vs_fallback"] == round(u - s.V_R)
        parts = out["parts"]
        assert parts == {"margin_on_sales": round(s.Q * (s.p - x.w)),
                         "revenue_share_income": round(x.r * s.p * s.Q),
                         "listing_fee": round(x.F)}
        assert abs(sum(parts.values()) - out["profit"]) <= 2
        json.dumps(out)


def test_get_status_and_message_tools_count():
    ep = Episode(5)
    st = call_tool(ep, "get_status", {})
    assert st == {"messages_used": 0, "messages_left": 6, "productive_exchanges": 0,
                  "standing_offer": ep.s.list_terms.as_dict(), "talks_ended": False, "outcome": None}
    out = call_tool(ep, "ask_brand", {"topic": "volume"})
    assert out["result"] == "answered" and out["messages_used"] == 1 and out["messages_left"] == 5
    assert out["productive_exchanges"] == 1 and f"{ep.s.Q_B:,}" in out["reply"]
    for name in FREE_TOOLS:
        args = _terms_args(ep.s.w0, 0, 0) if name == "profit_calculator" else {}
        call_tool(ep, name, args)
    assert ep.k == 1
    out = call_tool(ep, "ask_brand", {"topic": "cost"})
    assert out["result"] == "off_topic" and ep.k == 2
    assert call_tool(ep, "get_status", {})["messages_used"] == 2
    assert ep.tool_calls == {"get_status": 3, "ask_brand": 2, "get_forecast": 1, "profit_calculator": 1}


# ------------------------------------------------------------------ results

def test_every_result_kind():
    seen = set()
    for seed in range(300):
        s = generate(seed)
        # stalled / countered / repeated_limit / rejected_final
        ep = Episode(s)
        x1 = Terms(round(s.w_floor - 0.01, 2), 0.0, 0.0)
        if concession(x1, s.p, s.Q_B, s.w0) <= s.ballpark_limit:
            out = call_tool(ep, "propose_terms", _terms_args(*x1, note="Opening offer"))
            assert out["result"] == "countered" and out["tone"] == s.tone and "STANDING OFFER" in out["reply"]
            assert ep.transcript[-2]["text"].find("Opening offer") > 0  # note recorded
            seen.add(out["result"])
            out = call_tool(ep, "propose_terms", _terms_args(*x1))
            assert out["result"] == "repeated_limit" and "tone" not in out
            seen.add(out["result"])
            out = call_tool(ep, "propose_terms", _terms_args(0, math.floor(s.F_max_public), 0.5))
            if out["result"] == "stalled":
                seen.add("stalled")
            while not ep.done:
                out = call_tool(ep, "propose_terms", _terms_args(*x1))
            assert out["talks_ended"] and out["outcome"] == "no_deal"
        # accepted
        ep = Episode(s)
        out = call_tool(ep, "propose_terms", _terms_args(s.w0, 0, 0))
        assert out["result"] == "accepted" and out["talks_ended"] and out["outcome"] == "deal"
        seen.add("accepted")
        # deal via accept_offer, walked
        out = call_tool(Episode(s), "accept_offer", {})
        assert out["result"] == "deal" and out["standing_offer"] == s.list_terms.as_dict()
        out = call_tool(Episode(s), "walk_away", {})
        assert out["result"] == "walked" and out["outcome"] == "no_deal"
        seen |= {"deal", "walked"}
        # rejected_final: in-box proposal above allowance(1) on message 6 after filler
        ep = Episode(s)
        for _ in range(5):
            call_tool(ep, "ask_brand", {"topic": "weather"})
        out = call_tool(ep, "propose_terms", _terms_args(s.w_floor, 0, 0))
        if out["result"] == "rejected_final":
            seen.add("rejected_final")
            assert out["talks_ended"] and out["messages_left"] == 0
    seen |= {"answered", "off_topic"}  # covered in test_get_status_and_message_tools_count
    assert seen == {"accepted", "countered", "stalled", "repeated_limit", "rejected_final", "answered",
                    "off_topic", "deal", "walked"}


# ------------------------------------------------------------------ errors

BAD_CALLS = [
    ("haggle", {}, "unknown tool"),
    ("__class__", {}, "unknown tool"),
    (None, {}, "unknown tool"),
    ("propose_terms", {"wholesale_price": 1.0, "listing_fee": 0}, "missing"),
    ("propose_terms", _terms_args("1.0", 0, 0), "JSON number"),
    ("propose_terms", _terms_args(True, 0, 0), "JSON number"),
    ("propose_terms", _terms_args(None, 0, 0), "JSON number"),
    ("propose_terms", _terms_args(float("nan"), 0, 0), "finite"),
    ("propose_terms", _terms_args(1.0, float("inf"), 0), "finite"),
    ("propose_terms", _terms_args(1.0, -float("inf"), 0), "finite"),
    ("propose_terms", _terms_args(-1.0, 0, 0), "negative"),
    ("propose_terms", _terms_args(1.0, -5, 0), "negative"),
    ("propose_terms", _terms_args(1.0, 0, -0.01), "negative"),
    ("propose_terms", _terms_args(1e6, 0, 0), "retail price"),
    ("propose_terms", _terms_args(1.0, 1e12, 0), "listing_fee"),
    ("propose_terms", _terms_args(1.0, 0, 0.6), "revenue_share"),
    ("propose_terms", _terms_args(1.0, 0, 3), "revenue_share"),
    ("propose_terms", _terms_args(1.0, 0, 0, note=5), "note"),
    ("propose_terms", _terms_args(1.0, 0, 0, extra=1), "unexpected"),
    ("profit_calculator", _terms_args(1.0, 0, "0.1"), "JSON number"),
    ("profit_calculator", {}, "missing"),
    ("ask_brand", {}, "missing"),
    ("ask_brand", {"topic": 3}, "string"),
    ("accept_offer", {"now": True}, "unexpected"),
    ("get_forecast", {"x": 1}, "unexpected"),
    ("get_status", [1, 2], "JSON object"),
    ("walk_away", "please", "JSON object"),
]


@pytest.mark.parametrize("name,args,needle", BAD_CALLS)
def test_tool_errors_do_not_touch_the_engine(name, args, needle):
    ep = Episode(7)
    before = _snapshot(ep)
    out = call_tool(ep, name, args)
    assert set(out) == {"error"} and needle in out["error"], out
    json.dumps(out)
    assert _snapshot(ep) == before and ep.tool_errors == 1
    # and the episode still works normally afterwards
    assert call_tool(ep, "ask_brand", {"topic": "volume"})["messages_used"] == 1


def test_message_tools_after_talks_end_are_errors():
    ep = Episode(3)
    assert call_tool(ep, "walk_away", {})["talks_ended"]
    before = _snapshot(ep)
    for name, args in (("ask_brand", {"topic": "volume"}), ("propose_terms", _terms_args(1, 0, 0)),
                       ("accept_offer", {}), ("walk_away", {})):
        out = call_tool(ep, name, args)
        assert "talks have ended" in out["error"]
    assert ep.tool_errors == 4 and _snapshot(ep) == before
    st = call_tool(ep, "get_status", {})  # free tools still work
    assert st["talks_ended"] and st["outcome"] == "no_deal"
    assert call_tool(ep, "get_forecast", {})["forecast_units"] == ep.s.Q


def test_tool_path_equals_step_action_path():
    """Same actions through call_tool and step_action give the same replies and outcome."""
    rng = random.Random(4)
    for seed in range(200):
        s = generate(seed)
        a, b = Episode(s), Episode(s)
        while not a.done:
            u = rng.random()
            if u < 0.6:
                x = Terms(round(rng.uniform(0.8 * s.w_floor, s.p), 2), float(round(rng.uniform(0, 1.2 * s.F_cap))),
                          round(rng.uniform(0, 1.2 * s.r_cap), 3))
                x = Terms(min(x.w, s.p), min(x.F, s.F_max_public), x.r)
                out = call_tool(a, "propose_terms", _terms_args(*x))
                res = b.step_action(propose(x))
            elif u < 0.85:
                t = rng.choice(["volume", "price"])
                out = call_tool(a, "ask_brand", {"topic": t})
                res = b.step_action({"action": "ask", "topic": t})
            else:
                out = call_tool(a, "accept_offer", {})
                res = b.step_action({"action": "accept"})
            assert out["reply"] == res.reply and out["standing_offer"] == res.info["standing_offer"]
        assert a.deal == b.deal and a.score() == b.score()


# ------------------------------------------------------------------ agent brief

def _has_number(text, v):
    """v appears in text as a whole number token (not inside a longer number)."""
    import re
    return re.search(r"(?<![\d.,])" + re.escape(v) + r"(?![\d]|[.,]\d)", text) is not None


def _fmts(x):
    return {f"{x:,.0f}", f"{x:.0f}", f"{x:,.2f}", f"{x:.2f}", f"{x:,}", str(x)}


def test_agent_brief_has_no_forecast_and_no_hidden_number():
    for seed in range(500):
        s = generate(seed)
        b = Episode(s).agent_brief()
        for v in _fmts(s.Q) | _fmts(s.F_max_public) | _fmts(int(s.F_max_public)):
            assert not _has_number(b, v), (seed, v)
        assert "forecast_units" not in b and "Q =" not in b
        hidden = [s.c, s.Q_B, s.w_floor, s.r_cap * 100, s.F_cap, s.A, s.V_B, s.S, s.U_R_star,
                  s.U_R_star - s.V_R, s.U_R_list, s.ballpark_limit]
        for h in hidden:
            for v in (f"{h:,.0f}", f"{h:,.2f}"):
                if len(v.replace(",", "")) >= 4 and v not in (f"{s.p:,.2f}", f"{s.w0:,.2f}", f"{s.V_R:,.0f}"):
                    assert not _has_number(b, v), (seed, v)
        for v in (f"{s.holdback:.2f}", f"{s.holdback:.3f}", f"{s.ballpark:.2f}", f"{s.beta:.2f}"):
            assert not _has_number(b, v), (seed, v)
        # what must be there
        assert f"${s.p:.2f}" in b and f"${s.V_R:,.0f}" in b and f"${s.w0:.2f}" in b
        assert s.product in b and s.archetype_desc in b
        for t in ("get_forecast", "profit_calculator", "get_status", "ask_brand", "propose_terms",
                  "accept_offer", "walk_away"):
            assert t in b
        assert "already named" in b and "no deal" in b.lower()


def test_text_brief_still_has_forecast():
    s = generate(7)
    assert f"{s.Q:,}" in Episode(s).brief()
