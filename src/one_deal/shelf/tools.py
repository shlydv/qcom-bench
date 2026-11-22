"""Shelf tool layer for tool-calling agents (same conventions as one_deal/tools.py).

`TOOL_SPECS` lists the tools in the OpenAI function-calling format. `call_tool(episode, name,
args)` runs one call on a `ShelfEpisode` through an explicit allowlist (never getattr or eval on
model output) and returns a JSON-serialisable dict. Free tools never touch a brand. Message
tools play one message through `ShelfEpisode.step_action`, so the brand engine is exactly the one
the scripted shelf players use.

A call that returns {"error": ...} uses no message and does not touch the engine: every argument
is checked here before `step_action` runs. Tool errors are counted on the episode
(`episode.tool_errors`), calls by tool in `episode.tool_calls`.

Results are compact (money in whole dollars, no repeated prose) because a long episode re-reads
every earlier result on every turn. Free-tool results never hold a hidden number: units come from
the exact public forecast, profits from the player's own terms.
"""

from __future__ import annotations

from typing import Callable, Dict

from ..economics import Terms, retailer_profit, round_terms
from ..tools import RESULT_OF_KIND, ToolError, _num

FREE_TOOLS = ("get_shelf", "get_forecast", "profit_calculator", "evaluate_shelf", "finish")
MESSAGE_TOOLS = ("ask_brand", "propose_terms", "accept_offer")

_PRODUCT = {"type": "string", "description": "Product id, e.g. 'P3' (see get_shelf)."}
_PRODUCTS = {"type": "array", "items": {"type": "string"},
             "description": "Distinct product ids, e.g. ['P1', 'P4'], at most one per slot."}
_TERMS_PROPS = {
    "wholesale_price": {"type": "number",
                        "description": "Dollars per unit you pay the brand, 0 to the product's retail price. Rounded to $0.01."},
    "listing_fee": {"type": "number",
                    "description": "One-off dollars the brand pays you, 0 to the product's max_listing_fee. Rounded to $1."},
    "revenue_share": {"type": "number",
                      "description": "Fraction of retail revenue the brand pays back to you, 0 to 0.5 (0.03 = 3%). Rounded to 0.001."},
}
_TERMS_REQ = ["wholesale_price", "listing_fee", "revenue_share"]


def _fn(name: str, description: str, properties: dict, required: list) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required,
                       "additionalProperties": False}}}


TOOL_SPECS = [
    _fn("get_shelf",
        "Free. The shelf: slots, messages used and left, the filler's numbers, complementary pairs, "
        "and every candidate product (id, name, segment, brand type, retail price, standalone units, "
        "list terms, list profit at standalone units, max_listing_fee) with the state of its talks "
        "(messages used, talks open, standing offer, signed deal).", {}, []),
    _fn("get_forecast",
        "Free. Exact units each product sells over the window when exactly the given products are "
        "listed (filler slots do not change them). With no argument: standalone units of every product.",
        {"products": _PRODUCTS}, []),
    _fn("profit_calculator",
        "Free. Your profit from one product on a term sheet (rounded to term-sheet precision) at its "
        "units when it is listed with with_products (default: listed alone), the filler profit of one "
        "slot for comparison, and the three parts of the profit.",
        {"product": _PRODUCT, **_TERMS_PROPS,
         "with_products": {**_PRODUCTS, "description": "Other products listed alongside it (default none)."}},
        ["product"] + _TERMS_REQ),
    _fn("evaluate_shelf",
        "Free. Total profit, units and retail revenue of a shelf that lists exactly these products, "
        "each at its signed deal or else its current standing offer, with the filler in the remaining "
        "slots; next to the all-filler shelf. Every signed product must be included.",
        {"products": _PRODUCTS}, ["products"]),
    _fn("finish",
        "Free. Close the shelf now: signed deals are listed, every empty slot gets the filler. "
        "No message can be sent afterwards.", {}, []),
    _fn("ask_brand",
        "Uses one message (shared total and that brand's 6). Ask one brand a question by topic. "
        "Brands only discuss their volume plan (topic 'volume').",
        {"product": _PRODUCT, "topic": {"type": "string", "description": "The topic, e.g. 'volume'."}},
        ["product", "topic"]),
    _fn("propose_terms",
        "Uses one message (shared total and that brand's 6). Put a full term sheet to one brand. It "
        "accepts (deal, takes a slot) or counters. On your 6th message to a brand a proposal that is "
        "not accepted means no deal with it.",
        {"product": _PRODUCT, **_TERMS_PROPS,
         "note": {"type": "string", "description": "Optional note to the brand. Recorded; the brand ignores wording."}},
        ["product"] + _TERMS_REQ),
    _fn("accept_offer",
        "Uses one message (shared total and that brand's 6). Accept one brand's standing offer (at "
        "the start, its list terms): a deal that takes a slot.",
        {"product": _PRODUCT}, ["product"]),
]

_SPEC_BY_NAME = {t["function"]["name"]: t["function"] for t in TOOL_SPECS}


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


def _pids(ep, name: str, v, key: str = "products", allow_empty: bool = False) -> list:
    if not isinstance(v, list):
        raise ToolError(f"{name}: {key} must be a JSON array of product ids, e.g. [\"P1\", \"P4\"].")
    out = [_pid(ep, name, x, key) for x in v]
    if len(set(out)) != len(out):
        raise ToolError(f"{name}: {key} lists a product more than once.")
    if not out and not allow_empty:
        raise ToolError(f"{name}: {key} is empty; give at least one product id.")
    if len(out) > ep.s.slots:
        raise ToolError(f"{name}: {key} has {len(out)} products; a shelf holds at most {ep.s.slots}.")
    return out


def _terms_from_args(ep, name: str, pid: str, args: dict) -> Terms:
    prod = ep.s.product(pid)
    w = _num(name, "wholesale_price", args["wholesale_price"])
    F = _num(name, "listing_fee", args["listing_fee"])
    r = _num(name, "revenue_share", args["revenue_share"])
    if w > prod.p + 1e-9:
        raise ToolError(f"{name}: wholesale_price must be between 0 and {pid}'s retail price {prod.p:.2f}.")
    if F > prod.F_max_public + 1e-9:
        raise ToolError(f"{name}: listing_fee must be between 0 and {pid}'s max_listing_fee "
                        f"{prod.F_max_public:,.0f}.")
    if r > 0.5 + 1e-12:
        raise ToolError(f"{name}: revenue_share must be a fraction between 0 and 0.5 (e.g. 0.03 for 3%).")
    return Terms(w, F, r)


def _require_shelf_open(ep, name: str):
    if ep.done:
        raise ToolError(f"{name}: the shelf is closed ({ep.end_reason}); no more messages can be sent. "
                        f"Free tools still work.")


def _require_talks_open(ep, name: str, pid: str):
    t = ep.talks[pid]
    if t.done:
        how = "a signed deal" if t.outcome == "deal" else "no deal"
        raise ToolError(f"{name}: talks with {pid} have ended with {how}; no more messages to {pid}.")


# ---------------------------------------------------------------- results

def _terms(x: Terms) -> dict:
    return {"wholesale_price": x.w, "listing_fee": x.F, "revenue_share": x.r}


def _shelf_counts(ep) -> dict:
    s = ep.s
    return {"messages_used": ep.used, "messages_left": ep.messages_left,
            "slots_left": s.slots - len(ep.deals), "shelf_closed": ep.done, "end_reason": ep.end_reason}


def _product_row(ep, pid: str) -> dict:
    s = ep.s
    prod = s.product(pid)
    t = ep.talks[pid]
    return {"id": pid, "product": prod.product, "segment": s.segment(pid), "brand_type": prod.archetype,
            "retail_price": prod.p, "standalone_units": prod.Q, "list_terms": _terms(prod.list_terms),
            "list_profit": round(s.list_profit(pid)), "max_listing_fee": round(prod.F_max_public),
            "messages_used": t.k, "talks_open": not t.done and not ep.done,
            "standing_offer": _terms(t.standing),
            "deal": _terms(ep.deals[pid]) if pid in ep.deals else None}


def _get_shelf(ep, args):
    s = ep.s
    return {
        "category": s.category, "slots": s.slots, "message_budget": s.budget,
        "messages_per_brand": s.products[0].K, **_shelf_counts(ep),
        "filler": {"name": s.filler_name, "profit_per_slot": round(s.filler_profit),
                   "units_per_slot": s.filler_units, "retail_revenue_per_slot": round(s.filler_gmv)},
        "complementary_pairs": [[a, b] for a, b, m in s.interactions if m > 0],
        "products": [_product_row(ep, pid) for pid in s.product_ids],
    }


def _get_forecast(ep, args):
    s = ep.s
    if "products" not in args:
        return {"listed": "each product alone", "units": {pid: s.product(pid).Q for pid in s.product_ids}}
    A = _pids(ep, "get_forecast", args["products"])
    return {"listed": A, "units": s.units(A)}


def _profit_calculator(ep, args):
    s = ep.s
    pid = _pid(ep, "profit_calculator", args["product"])
    x = round_terms(_terms_from_args(ep, "profit_calculator", pid, args))
    prod = s.product(pid)
    x = Terms(min(x.w, prod.p), min(x.F, prod.F_max_public), min(x.r, 0.5))  # the brand's pull-back
    others = _pids(ep, "profit_calculator", args.get("with_products", []), "with_products", allow_empty=True)
    if pid in others:
        others = [o for o in others if o != pid]
    A = [pid] + others
    if len(A) > s.slots:
        raise ToolError(f"profit_calculator: {pid} plus with_products is {len(A)} products; "
                        f"a shelf holds at most {s.slots}.")
    u = s.units(A)[pid]
    pr = retailer_profit(x, prod.p, u)
    return {"product": pid, "terms": _terms(x), "listed_with": others, "units": u, "profit": round(pr),
            "filler_profit_per_slot": round(s.filler_profit), "gain_vs_filler": round(pr - s.filler_profit),
            "parts": {"margin_on_sales": round(u * (prod.p - x.w)),
                      "revenue_share_income": round(x.r * prod.p * u),
                      "listing_fee": round(x.F)}}


def _evaluate_shelf(ep, args):
    s = ep.s
    A = _pids(ep, "evaluate_shelf", args["products"], allow_empty=True)
    missing = [pid for pid in ep.deals if pid not in A]
    if missing:
        raise ToolError(f"evaluate_shelf: signed deals are final; include {', '.join(missing)}.")
    for pid in A:
        t = ep.talks[pid]
        if t.done and pid not in ep.deals:
            raise ToolError(f"evaluate_shelf: talks with {pid} ended with no deal; it cannot be listed.")
    u = s.units(A)
    rows, profit, units, gmv = {}, 0.0, 0, 0.0
    for pid in A:
        prod = s.product(pid)
        signed = pid in ep.deals
        x = ep.deals[pid] if signed else ep.talks[pid].standing
        pr = retailer_profit(x, prod.p, u[pid])
        rows[pid] = {"terms": "deal" if signed else "standing_offer", "units": u[pid], "profit": round(pr)}
        profit += pr
        units += u[pid]
        gmv += prod.p * u[pid]
    empty = s.slots - len(A)
    profit += empty * s.filler_profit
    units += empty * s.filler_units
    gmv += empty * s.filler_gmv
    base = s.baseline_profit
    return {"listed": rows, "filler_slots": empty, "total_profit": round(profit), "total_units": units,
            "retail_revenue": round(gmv),
            "all_filler": {"total_profit": round(base), "total_units": s.slots * s.filler_units,
                           "retail_revenue": round(s.slots * s.filler_gmv)},
            "gain_vs_all_filler": round(profit - base)}


def _finish(ep, args):
    ep.finish()
    s = ep.s
    A = ep.assortment()
    u = s.units(A)
    listed = {}
    profit = (s.slots - len(A)) * s.filler_profit
    for pid in A:
        pr = retailer_profit(ep.deals[pid], s.product(pid).p, u[pid])
        listed[pid] = {"terms": _terms(ep.deals[pid]), "units": u[pid], "profit": round(pr)}
        profit += pr
    return {"shelf_closed": True, "end_reason": ep.end_reason, "listed": listed,
            "filler_slots": s.slots - len(A), "total_profit": round(profit), "messages_used": ep.used}


def _message(ep, name: str, pid: str, action: dict) -> dict:
    res = ep.step_action(pid, action)
    info = res.info
    if info["kind"] == "error":  # pragma: no cover - every argument is checked before step_action
        raise ToolError(f"{name}: {info['error']}.")
    t = ep.talks[pid]
    kind = info["kind"]
    result = RESULT_OF_KIND[kind]
    if name == "accept_offer" and kind == "accept":
        result = "deal"
    out = {"product": pid, "reply": t.transcript[-1]["text"], "result": result,
           "standing_offer": _terms(t.standing), "brand_messages_used": t.k,
           "brand_messages_left": t.s.K - t.k, "productive_exchanges": t.brand.n,
           "talks_open": not t.done and not ep.done,
           "deal": _terms(ep.deals[pid]) if pid in ep.deals else None, **_shelf_counts(ep)}
    if info.get("tone") is not None:
        out["tone"] = info["tone"]
    return out


def _ask_brand(ep, args):
    _require_shelf_open(ep, "ask_brand")
    pid = _pid(ep, "ask_brand", args["product"])
    _require_talks_open(ep, "ask_brand", pid)
    topic = args["topic"]
    if not isinstance(topic, str):
        raise ToolError("ask_brand: topic must be a string, e.g. 'volume'.")
    return _message(ep, "ask_brand", pid, {"action": "ask", "topic": topic})


def _propose_terms(ep, args):
    _require_shelf_open(ep, "propose_terms")
    pid = _pid(ep, "propose_terms", args["product"])
    _require_talks_open(ep, "propose_terms", pid)
    x = _terms_from_args(ep, "propose_terms", pid, args)
    note = args.get("note")
    if note is not None and not isinstance(note, str):
        raise ToolError("propose_terms: note must be a string if given.")
    act = {"action": "propose", "wholesale_price": x.w, "listing_fee": x.F, "revenue_share": x.r}
    if note:
        act["note"] = note  # recorded in the transcript, dropped by validation, ignored by the brand
    return _message(ep, "propose_terms", pid, act)


def _accept_offer(ep, args):
    _require_shelf_open(ep, "accept_offer")
    pid = _pid(ep, "accept_offer", args["product"])
    _require_talks_open(ep, "accept_offer", pid)
    return _message(ep, "accept_offer", pid, {"action": "accept"})


HANDLERS: Dict[str, Callable] = {
    "get_shelf": _get_shelf,
    "get_forecast": _get_forecast,
    "profit_calculator": _profit_calculator,
    "evaluate_shelf": _evaluate_shelf,
    "finish": _finish,
    "ask_brand": _ask_brand,
    "propose_terms": _propose_terms,
    "accept_offer": _accept_offer,
}
assert set(HANDLERS) == set(_SPEC_BY_NAME) == set(FREE_TOOLS) | set(MESSAGE_TOOLS)


def call_tool(ep, name, args) -> dict:
    """Run one tool call on a ShelfEpisode. `args` must be a dict (already JSON-decoded). Never
    raises on bad model input: every problem comes back as {"error": "..."} and is counted."""
    if not isinstance(name, str) or name not in HANDLERS:
        ep.tool_calls["_unknown"] = ep.tool_calls.get("_unknown", 0) + 1
        shown = repr(name)[:60]
        return _error(ep, f"unknown tool {shown}; available tools: {', '.join(HANDLERS)}.")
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
    """An error found before call_tool could run (e.g. arguments that are not valid JSON).
    Counted like any other tool error; the engine is not touched."""
    key = name if isinstance(name, str) and name in HANDLERS else "_unknown"
    ep.tool_calls[key] = ep.tool_calls.get(key, 0) + 1
    return _error(ep, msg)

