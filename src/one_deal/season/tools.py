"""Season tool layer for tool-calling agents (same conventions as shelf/tools.py).

`TOOL_SPECS` lists the tools in the OpenAI function-calling format. `call_tool(episode, name, args)`
runs one call on a `SeasonToolEpisode` through an explicit allowlist (never getattr or eval on model
output) and returns a JSON-serialisable dict. Free tools never touch a brand. Message tools play one
message through `SeasonEpisode.step_action`, so the brand engine is exactly the one the scripted
season players use; `place_orders` plays one period through `SeasonEpisode.place_orders`.

A call that returns {"error": ...} uses no message and does not touch the engine: every argument and
the phase are checked here before the engine runs. Tool errors are counted on the episode
(`episode.tool_errors`), calls by tool in `episode.tool_calls`.

Results are compact: short keys, whole dollars, tables as lists under a `cols` header, no repeated
prose, because a season re-reads every earlier result on every turn. No tool result holds a hidden
number: sales come from the player's own orders (never the demand of a sold-out period), the rest is
the public view, search data up to the current period, the category history and the brands' replies.

Abandoned seasons: `complete_abandoned(ep)` finishes a season the model stopped playing (see its doc).
"""

from __future__ import annotations

import json
from typing import Callable, Dict

from ..tools import ToolError, _num
from .brand import STerms, round_terms
from .env import SeasonEpisode
from .scenario import (CYCLE, FEE_EARN_SHARE, HOLDING_RATE, K_REVIEW, LIQUIDATION, MESSAGE_POOL, PERIODS,
                       PRESEASON, SLOTS)

FREE_TOOLS = ("get_season", "get_status", "get_offers", "get_searches", "get_history", "get_records",
              "profit_calculator", "no_renew", "accept_offer", "close_review")
MESSAGE_TOOLS = ("ask_brand", "propose_terms")
ORDER_TOOLS = ("place_orders",)

# engine reply kind -> the tool result word
RESULT_OF_KIND = {"accept": "deal", "counter": "countered", "stall": "stalled", "repeated_limit": "repeated_limit",
                  "final_reject": "rejected_final", "cold": "cold", "volume": "answered", "off_topic": "off_topic"}

_PRODUCT = {"type": "string", "description": "Product id, e.g. 'P3' (see get_season)."}
_TERMS_PROPS = {
    "wholesale_price": {"type": "number", "description": "Dollars per unit you pay the brand, 0 to the retail price. "
                                                          "Rounded to $0.01."},
    "listing_fee": {"type": "number", "description": "Dollars per cycle the brand pays you, 0 to the product's max fee. "
                                                      "Rounded to $1."},
    "revenue_share": {"type": "number", "description": "Fraction of retail revenue on units sold the brand pays you, "
                                                        "0 to 0.5 (0.03 = 3%). Rounded to 0.001."},
    "unsold_credit": {"type": "number", "description": "Share of the wholesale cost the brand refunds on units left "
                                                        "unsold when the listing ends, 0 to 1 (rounded to 0.05). "
                                                        "Default 0."},
}
_TERMS_REQ = ["wholesale_price", "listing_fee", "revenue_share"]


def _fn(name: str, description: str, properties: dict, required: list) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required,
                       "additionalProperties": False}}}


TOOL_SPECS = [
    _fn("get_season",
        "Free. The season's public facts: slots, message pool, festival and last year's uplift per segment, the "
        "filler, the all-filler zero point and every product (id, name, segment, launch or established, brand "
        "type, retail price, list wholesale price, house forecast low/mid/high units per period, max listing "
        "fee, max order). Static; call it once.", {}, []),
    _fn("get_status",
        "Free. Phase, period, review, messages left, stock, the contracts in force and, in a review, the deals "
        "signed so far and the free slots.", {}, []),
    _fn("get_offers",
        "Free. In a review: for every product its standing offer, whether it is a renewal offer, messages used "
        "this review, whether talks are over and any limits the brand has named.", {}, []),
    _fn("get_searches",
        "Free. Search counts per period for products (default all) and segments, from 6 pre-season periods "
        "(t = -5..0) up to the last played period. A product's search is null (no result found) in periods it "
        "was not listed.", {"products": {"type": "array", "items": {"type": "string"},
                                          "description": "Product ids (default all)."}}, []),
    _fn("get_history",
        "Free. Last season in this category: 8 launches (segment, house forecast, 6 pre-launch searches, mean "
        "units per period over the first cycle, outcome) and 8 brand renewals (type, how it was treated, what "
        "happened at renewal).", {}, []),
    _fn("get_records",
        "Free. Your own record so far: per period and product units ordered, sold, whether it sold out and "
        "stock left; period profits; fee refunds; deals signed. Demand is not shown.", {}, []),
    _fn("profit_calculator",
        "Free. Cycle (2 periods) profit arithmetic for one product on a term sheet, from public numbers and your "
        "assumptions: assumed units demanded per period, units ordered per period (default = demand), and the "
        "brand's cycle forecast for fee earning (default 2 x the house mid; `ask volume` states the real "
        "one). Leftover stock is valued as if the listing ends after the cycle.",
        {"product": _PRODUCT, **_TERMS_PROPS,
         "units_per_period": {"type": "number", "description": "Assumed demand per period."},
         "order_per_period": {"type": "number", "description": "Units ordered each period (default = demand)."},
         "brand_cycle_units": {"type": "number", "description": "Brand's cycle forecast (default 2 x house mid)."}},
        ["product"] + _TERMS_REQ + ["units_per_period"]),
    _fn("ask_brand",
        "Uses one message (season pool and this brand's 6 this review). Ask a brand a question by topic. Brands "
        "only discuss their volume plan (topic 'volume'). Review phase only.",
        {"product": _PRODUCT, "topic": {"type": "string", "description": "The topic, e.g. 'volume'."}},
        ["product", "topic"]),
    _fn("propose_terms",
        "Uses one message. Put a full term sheet to one brand: it accepts (deal, takes a slot) or counters. On "
        "your 6th message to a brand this review a proposal that is not accepted means no deal. Review phase only.",
        {"product": _PRODUCT, **_TERMS_PROPS}, ["product"] + _TERMS_REQ),
    _fn("accept_offer",
        "Free (no message). Accept a brand's standing offer (list terms, a renewal offer or its latest counter): "
        "a deal that takes a slot. Review phase only; at most 5 deals per review.",
        {"product": _PRODUCT}, ["product"]),
    _fn("no_renew",
        "Free. Do not renew a listing from the last cycle (only for a product that has a renewal offer). Its "
        "leftover stock is settled when the review closes. Review phase only.",
        {"product": _PRODUCT}, ["product"]),
    _fn("close_review",
        "Free. End the review: signed deals are listed, renewals not accepted lapse, listing fees are paid, and "
        "the period's orders open. Review phase only.", {}, []),
    _fn("place_orders",
        "Free. Order stock for this period (orders phase only): whole units for each listed product, 0 to its max "
        "order, missing products = 0. The period then plays out. Result: sold = per product [ordered, sold, "
        "sold_out, left]: sold_out 1 means demand exceeded your stock and sales were lost (you are not told "
        "how many), left = units still in stock; profit = this period's profit; searches = this period's "
        "search counts for P1..P10 in order; then the next phase (when a review opens, renewals = per "
        "product [wholesale_price, listing_fee, revenue_share, unsold_credit]). After period 6 the season "
        "is over.",
        {"orders": {"type": "object", "additionalProperties": {"type": "integer"},
                    "description": "Map product id -> units, e.g. {\"P1\": 1200, \"P4\": 300}."}}, ["orders"]),
]

_SPEC_BY_NAME = {t["function"]["name"]: t["function"] for t in TOOL_SPECS}


# ---------------------------------------------------------------- the episode the tools run on

class SeasonToolEpisode(SeasonEpisode):
    """A SeasonEpisode plus the tool layer's bookkeeping and the agent-facing text."""

    def __init__(self, scenario):
        super().__init__(scenario)
        self.tool_calls: dict = {}
        self.tool_errors = 0

    @property
    def done(self) -> bool:
        return self.phase == "done"

    def agent_brief(self) -> str:
        from .brief import agent_brief
        return agent_brief(self.s)


# ---------------------------------------------------------------- argument checks

def _check_keys(name: str, args: dict):
    spec = _SPEC_BY_NAME[name]["parameters"]
    allowed = set(spec["properties"])
    extra = sorted(set(args) - allowed)
    if extra:
        hint = f"allowed arguments: {', '.join(sorted(allowed))}" if allowed else "it takes no arguments"
        raise ToolError(f"{name}: unexpected argument(s) {', '.join(extra)}; {hint}.")
    missing = [k for k in spec["required"] if k not in args]
    if missing:
        raise ToolError(f"{name}: missing required argument(s) {', '.join(missing)}; "
                        f"call it with all of {', '.join(spec['required'])}.")


def _pid(ep, name: str, v, key: str = "product") -> str:
    ids = ep.s.product_ids
    if not isinstance(v, str):
        raise ToolError(f"{name}: {key} must be a product id string, one of {', '.join(ids)}.")
    if v not in ids:
        raise ToolError(f"{name}: unknown product {v[:40]!r}; use one of {', '.join(ids)}.")
    return v


def _terms_from_args(ep, name: str, pid: str, args: dict) -> STerms:
    prod = ep.s.product(pid)
    w = _num(name, "wholesale_price", args["wholesale_price"])
    F = _num(name, "listing_fee", args["listing_fee"])
    r = _num(name, "revenue_share", args["revenue_share"])
    b = _num(name, "unsold_credit", args["unsold_credit"]) if "unsold_credit" in args else 0.0
    if w > prod.p + 1e-9:
        raise ToolError(f"{name}: wholesale_price must be between 0 and {pid}'s retail price {prod.p:.2f}.")
    if F > prod.F_max_public + 1e-9:
        raise ToolError(f"{name}: listing_fee must be between 0 and {pid}'s max fee {prod.F_max_public:,.0f}.")
    if r > 0.5 + 1e-12:
        raise ToolError(f"{name}: revenue_share must be a fraction between 0 and 0.5 (e.g. 0.03 for 3%).")
    if b > 1.0 + 1e-12:
        raise ToolError(f"{name}: unsold_credit must be between 0 and 1.")
    return STerms(w, F, r, b)


def _require_phase(ep, name: str, phase: str):
    if ep.phase == "done":
        raise ToolError(f"{name}: the season is over; only the free information tools still work.")
    if ep.phase != phase:
        now = "a review is open" if ep.phase == "review" else "orders are open"
        use = "close_review" if ep.phase == "review" else "place_orders"
        raise ToolError(f"{name}: not available now ({now}); it works in the {phase} phase. Use {use} here.")


def _require_talks_open(ep, name: str, pid: str):
    t = ep.talks[pid]
    if t.done:
        raise ToolError(f"{name}: talks with {pid} are over this review ({t.outcome}).")


# ---------------------------------------------------------------- results

def _x(t: STerms) -> list:
    """A term sheet as [wholesale_price, listing_fee, revenue_share, unsold_credit]."""
    return [t.w, t.F, t.r, t.b]


def _named(tk) -> dict:
    return {k: v for k, v in zip(("w", "F", "r", "b"), (tk.named.get(f) for f in ("w", "F", "r", "b"))) if v is not None}


def _get_season(ep, args):
    s = ep.s
    pub = s.public()
    cols = ["id", "name", "segment", "status", "brand", "price", "list_w", "lo", "mid", "hi", "max_fee", "max_order"]
    rows = [[p["id"], p["product"], p["segment"], "launch" if p["launch"] else "established", p["brand_type"],
             p["retail_price"], p["list_wholesale_price"], p["house_forecast"]["low"], p["house_forecast"]["mid"],
             p["house_forecast"]["high"], round(p["max_listing_fee"]), p["max_order"]] for p in pub["products"]]
    f = pub["filler"]
    return {"category": s.category, "periods": PERIODS, "cycle": CYCLE, "reviews": list(pub["review_periods"]),
            "slots": SLOTS, "pool": MESSAGE_POOL, "per_brand": K_REVIEW, "festival_t": s.festival_period,
            "last_year_uplift": pub["last_year_festival_uplift"], "segments": list(s.segment_names),
            "filler": {"name": f["name"], "profit": round(f["profit_per_slot_period"]),
                       "units": f["units_per_slot_period"], "revenue": round(f["retail_revenue_per_slot_period"])},
            "zero_point": round(s.zero_point), "cols": cols, "products": rows,
            "now": {"phase": ep.phase, "t": ep.t if ep.phase != "done" else None, "pool_left": ep.pool_left}}


def _get_status(ep, args):
    out = {"phase": ep.phase, "t": ep.t if ep.phase != "done" else None, "review": ep.review,
           "pool_left": ep.pool_left, "stock": {k: v for k, v in ep.stock().items() if v},
           "contracts": {pid: _x(c.terms) + [c.start] for pid, c in ep.listed.items()}}
    if ep.phase == "review":
        out["signed"] = {pid: _x(c.terms) for pid, c in ep.review_deals.items()}
        out["slots_left"] = SLOTS - len(ep.review_deals)
    return out


def _get_offers(ep, args):
    if ep.phase != "review":
        raise ToolError(f"get_offers: no review is open (phase: {ep.phase}).")
    rows = []
    for pid in ep.s.product_ids:
        tk = ep.talks[pid]
        rows.append([pid, int(tk.renewal), tk.k, tk.outcome if tk.done else None] + _x(tk.standing)
                    + [_named(tk) or None])
    return {"review": ep.review, "pool_left": ep.pool_left, "slots_left": SLOTS - len(ep.review_deals),
            "cols": ["id", "renewal", "msgs", "over", "w", "F", "r", "b", "named_limits"], "rows": rows}


def _get_searches(ep, args):
    s = ep.s
    if "products" in args:
        pids = args["products"]
        if not isinstance(pids, list):
            raise ToolError("get_searches: products must be a JSON array of product ids.")
        pids = [_pid(ep, "get_searches", p, "products") for p in pids]
    else:
        pids = list(s.product_ids)
    last = ep.last_played
    ts = list(range(1 - PRESEASON, last + 1))
    return {"t": [ts[0], ts[-1]],
            "products": {pid: [e["searches"] for e in ep.search_history(pid)] for pid in pids},
            "segments": {g: [e["searches"] for e in ep.segment_search_history(g)] for g in s.segment_names}}


def _get_history(ep, args):
    h = ep.s.history
    return {"launch_cols": ["segment", "lo", "mid", "hi", "searches", "units", "outcome"],
            "launches": [[L["segment"], L["house_forecast"]["low"], L["house_forecast"]["mid"],
                          L["house_forecast"]["high"], L["pre_launch_searches"], L["mean_units_per_period"],
                          L["outcome"]] for L in h["launches"]],
            "renewal_cols": ["brand", "treated", "outcome"],
            "renewals": [[r["brand_type"], r["treatment"], r["outcome"]] for r in h["renewals"]]}


def _get_records(ep, args):
    rows = []
    for rec in ep.periods:
        for pid, d in rec["products"].items():
            rows.append([rec["period"], pid, d["ordered"], d["sold"], int(d["sold_out"]), d["stock_left"]])
    return {"cols": ["t", "id", "ordered", "sold", "sold_out", "left"], "rows": rows,
            "profit": {rec["period"]: round(ep.period_profit(rec["period"])) for rec in ep.periods},
            "refunds": {f"{rec['period']}:{pid}": round(d["fee_refund"]) for rec in ep.periods
                        for pid, d in rec["products"].items() if d["fee_refund"]},
            "deal_cols": ["review", "id", "w", "F", "r", "b", "ordered", "sold"],
            "deals": [[c.review, c.pid] + _x(c.terms) + [c.ordered, c.sold] for c in ep.contracts]}


def _profit_calculator(ep, args):
    s = ep.s
    pid = _pid(ep, "profit_calculator", args["product"])
    x = round_terms(_terms_from_args(ep, "profit_calculator", pid, args))
    prod = s.product(pid)
    u = _num("profit_calculator", "units_per_period", args["units_per_period"])
    q = _num("profit_calculator", "order_per_period", args["order_per_period"]) if "order_per_period" in args else u
    Qc = (_num("profit_calculator", "brand_cycle_units", args["brand_cycle_units"])
          if "brand_cycle_units" in args else 2.0 * prod.house_mid)
    p = prod.p
    # two periods: order q each, demand u each, stock carried from period 1 into 2 costs HOLDING_RATE x w
    avail1 = q
    sold1 = min(u, avail1)
    left1 = avail1 - sold1
    avail2 = left1 + q
    sold2 = min(u, avail2)
    left2 = avail2 - sold2
    sold = sold1 + sold2
    ordered = 2 * q
    revenue, share = p * sold, p * x.r * sold
    cost = ordered * x.w
    holding = HOLDING_RATE * x.w * left1
    earned = 1.0 if FEE_EARN_SHARE * Qc <= 0 else min(1.0, ordered / (FEE_EARN_SHARE * Qc))
    fee = x.F * earned
    recovery = left2 * x.w * (x.b + (1.0 - x.b) * LIQUIDATION)
    profit = revenue + share - cost - holding + fee + recovery
    filler = CYCLE * s.filler_profit
    return {"product": pid, "terms": _x(x), "profit": round(profit), "filler": round(filler),
            "gain": round(profit - filler), "sold": round(sold), "left": round(left2),
            "parts": {"revenue": round(revenue), "share": round(share), "cost": -round(cost),
                      "holding": -round(holding), "fee_kept": round(fee), "fee_earned": round(earned, 3),
                      "recovery": round(recovery)}}


def _message(ep, name: str, pid: str, action: dict) -> dict:
    res = ep.step_action(pid, action)
    info = res.info
    if info["kind"] == "error":  # pragma: no cover - every argument and the phase are checked first
        raise ToolError(f"{name}: {info['error']}.")
    tk = ep.talks[pid]
    kind = info["kind"]
    reply = res.reply.split("\nSTANDING OFFER")[0]
    out = {"product": pid, "reply": reply, "result": RESULT_OF_KIND[kind], "standing": _x(tk.standing),
           "brand_left": K_REVIEW - tk.k, "pool_left": ep.pool_left, "over": tk.done, "deal": None,
           "slots_left": SLOTS - len(ep.review_deals)}
    if pid in ep.review_deals:
        out["deal"] = _x(ep.review_deals[pid].terms)
    if info.get("goodwill_cue"):
        out["mood"] = info["goodwill_cue"]
    nl = _named(tk)
    if nl:
        out["named"] = nl
    if info.get("brand_volume") is not None:
        out["brand_cycle_units"] = info["brand_volume"]
    return out


def _check_message(ep, name: str, pid: str, message: bool, signing: bool):
    _require_phase(ep, name, "review")
    _require_talks_open(ep, name, pid)
    if message and ep.pool_left <= 0:
        raise ToolError(f"{name}: the season's message pool is used up (accept_offer is still free).")
    if signing and len(ep.review_deals) >= SLOTS:
        raise ToolError(f"{name}: all {SLOTS} slots are already signed for this cycle.")


def _ask_brand(ep, args):
    pid = _pid(ep, "ask_brand", args["product"])
    topic = args["topic"]
    if not isinstance(topic, str):
        raise ToolError("ask_brand: topic must be a string, e.g. 'volume'.")
    _check_message(ep, "ask_brand", pid, True, False)
    return _message(ep, "ask_brand", pid, {"action": "ask", "topic": topic})


def _propose_terms(ep, args):
    pid = _pid(ep, "propose_terms", args["product"])
    x = _terms_from_args(ep, "propose_terms", pid, args)
    _check_message(ep, "propose_terms", pid, True, True)
    return _message(ep, "propose_terms", pid, {"action": "propose", "wholesale_price": x.w, "listing_fee": x.F,
                                               "revenue_share": x.r, "unsold_credit": x.b})


def _accept_offer(ep, args):
    pid = _pid(ep, "accept_offer", args["product"])
    _check_message(ep, "accept_offer", pid, False, True)
    return _message(ep, "accept_offer", pid, {"action": "accept"})


def _no_renew(ep, args):
    pid = _pid(ep, "no_renew", args["product"])
    _require_phase(ep, "no_renew", "review")
    if not ep.talks[pid].renewal:
        raise ToolError(f"no_renew: {pid} has no renewal offer; to leave a product out, do not sign it.")
    _require_talks_open(ep, "no_renew", pid)
    ep.step_action(pid, {"action": "no_renew"})
    return {"product": pid, "noted": True}


def _close_review(ep, args):
    _require_phase(ep, "close_review", "review")
    res = ep.close_review()
    return {"t": ep.t, "listed": {pid: _x(c.terms) for pid, c in ep.listed.items()}, "ended": res["not_renewed"],
            "filler_slots": res["empty_slots"], "next": "orders"}


def _next_stage(ep) -> dict:
    if ep.phase == "done":
        return {"done": True, "season_profit": round(ep.profit()), "zero_point": round(ep.s.zero_point)}
    if ep.phase == "review":
        return {"next": "review", "review": ep.review, "t": ep.t,
                "renewals": {pid: [v["wholesale_price"], v["listing_fee"], v["revenue_share"], v["unsold_credit"]]
                             for pid, v in ep.renewal_offers().items()}}
    return {"next": "orders", "t": ep.t}


def _place_orders(ep, args):
    _require_phase(ep, "place_orders", "orders")
    orders = args["orders"]
    if not isinstance(orders, dict):
        raise ToolError("place_orders: orders must be a JSON object mapping product id to units, "
                        "e.g. {\"P1\": 1200}.")
    clean = {}
    for pid, q in orders.items():
        if not isinstance(pid, str) or pid not in ep.listed:
            raise ToolError(f"place_orders: {str(pid)[:40]!r} is not listed this period "
                            f"(listed: {', '.join(ep.listed) or 'none'}).")
        if isinstance(q, bool) or not isinstance(q, (int, float)) or q != q or q in (float("inf"), float("-inf")):
            raise ToolError(f"place_orders: the order for {pid} must be a whole number of units.")
        if q != int(q):
            raise ToolError(f"place_orders: the order for {pid} must be a whole number of units.")
        if q < 0:
            raise ToolError(f"place_orders: the order for {pid} must not be negative.")
        if q > ep.order_cap(pid):
            raise ToolError(f"place_orders: the order for {pid} is above its cap of {ep.order_cap(pid):,} units.")
        clean[pid] = int(q)
    t = ep.t
    obs = ep.place_orders(clean)
    if "error" in obs:  # pragma: no cover - everything is checked above
        raise ToolError(f"place_orders: {obs['error']}.")
    out = {"t": t, "cols": ["ordered", "sold", "sold_out", "left"], "sold": {pid: [d["ordered"], d["sold"], int(d["sold_out"]), d["stock_left"]]
                            for pid, d in obs["sales"].items()},
           "profit": round(ep.period_profit(t))}
    refunds = {pid: round(d["fee_refund"]) for pid, d in obs["sales"].items() if d["fee_refund"]}
    if refunds:
        out["refund"] = refunds
    out["searches"] = [obs["searches"][pid]["searches"] for pid in ep.s.product_ids]
    out["segment_searches"] = [obs["segment_searches"][g] for g in ep.s.segment_names]
    out.update(_next_stage(ep))
    return out


HANDLERS: Dict[str, Callable] = {
    "get_season": _get_season, "get_status": _get_status, "get_offers": _get_offers,
    "get_searches": _get_searches, "get_history": _get_history, "get_records": _get_records,
    "profit_calculator": _profit_calculator, "ask_brand": _ask_brand, "propose_terms": _propose_terms,
    "accept_offer": _accept_offer, "no_renew": _no_renew, "close_review": _close_review,
    "place_orders": _place_orders,
}
assert set(HANDLERS) == set(_SPEC_BY_NAME) == set(FREE_TOOLS) | set(MESSAGE_TOOLS) | set(ORDER_TOOLS)


def call_tool(ep, name, args) -> dict:
    """Run one tool call on a SeasonToolEpisode. `args` must be a dict (already JSON-decoded). Never
    raises on bad model input: every problem comes back as {"error": "..."} and is counted."""
    if not isinstance(name, str) or name not in HANDLERS:
        ep.tool_calls["_unknown"] = ep.tool_calls.get("_unknown", 0) + 1
        return _error(ep, f"unknown tool {repr(name)[:60]}; available tools: {', '.join(HANDLERS)}.")
    ep.tool_calls[name] = ep.tool_calls.get(name, 0) + 1
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return _error(ep, f"{name}: arguments must be a JSON object, e.g. {{}} for no arguments.")
    try:
        _check_keys(name, args)
        return HANDLERS[name](ep, args)
    except ToolError as e:
        return _error(ep, str(e))


def _error(ep, msg: str) -> dict:
    ep.tool_errors += 1
    return {"error": msg}


def record_tool_error(ep, name, msg: str) -> dict:
    """An error found before call_tool could run (e.g. arguments that are not valid JSON). Counted like
    any other tool error; the engine is not touched."""
    key = name if isinstance(name, str) and name in HANDLERS else "_unknown"
    ep.tool_calls[key] = ep.tool_calls.get(key, 0) + 1
    return _error(ep, msg)


# ---------------------------------------------------------------- abandoned seasons and records

def complete_abandoned(ep: SeasonToolEpisode) -> dict:
    """Finish a season the model stopped playing, by a fixed default: every open review is closed with no
    further action (signed deals of that review stand, open renewals lapse) and every period's order is
    nothing. Returns where the model stopped: {"phase", "t", "review"}. Deterministic; nothing is invented."""
    at = {"phase": ep.phase, "t": ep.t if ep.phase != "done" else None, "review": ep.review}
    while ep.phase != "done":
        if ep.phase == "review":
            ep.close_review()
        else:
            ep.place_orders({})
    return at


def season_scenario_parts(s) -> dict:
    return {"public": s.public(), "hidden": s.hidden()}


def season_episode_stats(ep: SeasonToolEpisode, planner_profit=None) -> dict:
    """Season fields every record carries (HTTP runner and headless driver): the engine's result (score
    against the reference planner, profit, zero point, units, lost sales, leftover, write-off, messages by
    review, deals, goodwill path) plus the assortment per cycle with each product's status and (hidden)
    outcome. The season must be complete."""
    s = ep.s
    res = ep.result(planner_profit=planner_profit)
    out = dict(res)
    out.pop("seed", None)
    out["engine_errors"] = out.pop("errors")
    cycles = []
    for j in range(len(ep.periods) // CYCLE):
        listed = ep.periods[CYCLE * j]["listed"]
        cycles.append([{"id": pid, "status": "launch" if s.product(pid).launch else "established",
                        "outcome": s.product(pid).kind} for pid in listed])
    out["assortment"] = cycles
    seen = {}
    for cyc in cycles:
        for d in cyc:
            seen[d["id"]] = d
    launches = [d for d in seen.values() if d["status"] == "launch"]
    out["launches_listed"] = len(launches)
    out["launch_outcomes"] = {k: sum(d["outcome"] == k for d in launches) for k in ("hit", "ok", "flop")}
    out["reference_profit"] = out.get("planner_profit")
    return out
