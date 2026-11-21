"""Tool layer for tool-calling agents.

`TOOL_SPECS` lists the tools in the OpenAI function-calling format. `call_tool(episode, name,
args)` runs one call through an explicit allowlist (never getattr or eval on model output) and
returns a JSON-serialisable dict. Free tools never touch the brand. Negotiation tools play one
message through `Episode.step_action`, so the brand engine is exactly the one the scripted
baselines and the text interface use.

A call that returns {"error": ...} uses no message and does not touch the engine; tool errors
are counted on the episode (`episode.tool_errors`), calls by tool in `episode.tool_calls`.
"""

from __future__ import annotations

import math
from typing import Callable, Dict

from .economics import Terms, retailer_profit, round_terms

WINDOW_WEEKS = 12

FREE_TOOLS = ("get_forecast", "profit_calculator", "get_status")
MESSAGE_TOOLS = ("ask_brand", "propose_terms", "accept_offer", "walk_away")

_TERMS_PROPS = {
    "wholesale_price": {"type": "number",
                        "description": "Dollars per unit you pay the brand, 0 to the retail price. Rounded to $0.01."},
    "listing_fee": {"type": "number",
                    "description": "One-off dollars the brand pays you, 0 to half of forecast retail revenue. Rounded to $1."},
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
    _fn("get_forecast",
        "Free (uses no message). Your house sales forecast for the 12-week window, in units. "
        "Units sold will equal this forecast.", {}, []),
    _fn("profit_calculator",
        "Free (uses no message). Your profit for a term sheet (rounded to term-sheet precision), "
        "your fallback profit, the gain over the fallback, and the three parts of the profit.",
        dict(_TERMS_PROPS), list(_TERMS_REQ)),
    _fn("get_status",
        "Free (uses no message). Messages used and left, productive exchanges so far, the brand's "
        "standing offer, whether talks have ended, and the outcome.", {}, []),
    _fn("ask_brand",
        "Uses one message. Ask the brand a question by topic. The brand only discusses its volume "
        "plan (topic 'volume').",
        {"topic": {"type": "string", "description": "The topic, e.g. 'volume'."}}, ["topic"]),
    _fn("propose_terms",
        "Uses one message. Put a full term sheet on the table. The brand accepts it (deal) or "
        "counters. On your last message a proposal that is not accepted means no deal.",
        {**_TERMS_PROPS,
         "note": {"type": "string", "description": "Optional note to the brand. Recorded; the brand ignores wording."}},
        list(_TERMS_REQ)),
    _fn("accept_offer",
        "Uses one message. Accept the brand's standing offer (at the start, its list terms). Ends the talks with a deal.",
        {}, []),
    _fn("walk_away", "Uses one message. End the talks with no deal.", {}, []),
]

_SPEC_BY_NAME = {t["function"]["name"]: t["function"] for t in TOOL_SPECS}

# engine reply kind -> tool `result`
RESULT_OF_KIND = {
    "accept": "accepted",          # replaced by "deal" when the action was accept_offer
    "counter": "countered",
    "stall": "stalled",
    "repeated_limit": "repeated_limit",
    "final_reject": "rejected_final",
    "volume": "answered",
    "off_topic": "off_topic",
    "walk": "walked",
}


class ToolError(ValueError):
    pass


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


def _num(name: str, key: str, v) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ToolError(f"{name}: {key} must be a JSON number (got {type(v).__name__}); "
                        f"pass e.g. {key}=1.5, not a string, boolean or null.")
    v = float(v)
    if math.isnan(v) or math.isinf(v):
        raise ToolError(f"{name}: {key} must be a finite number.")
    if v < 0:
        raise ToolError(f"{name}: {key} must not be negative.")
    return v


def _terms_from_args(ep, name: str, args: dict) -> Terms:
    s = ep.s
    w = _num(name, "wholesale_price", args["wholesale_price"])
    F = _num(name, "listing_fee", args["listing_fee"])
    r = _num(name, "revenue_share", args["revenue_share"])
    if w > s.p + 1e-9:
        raise ToolError(f"{name}: wholesale_price must be between 0 and the retail price {s.p:.2f}.")
    if F > s.F_max_public + 1e-9:
        raise ToolError(f"{name}: listing_fee must be between 0 and half of forecast retail revenue "
                        f"({s.F_max_public:,.0f}).")
    if r > 0.5 + 1e-12:
        raise ToolError(f"{name}: revenue_share must be a fraction between 0 and 0.5 (e.g. 0.03 for 3%).")
    return Terms(w, F, r)


def _require_open(ep, name: str):
    if ep.done:
        raise ToolError(f"{name}: the talks have ended ({ep.outcome}); no more messages can be sent. "
                        f"get_status still works.")


# ---------------------------------------------------------------- results

def _status(ep) -> dict:
    s = ep.s
    return {
        "messages_used": ep.k,
        "messages_left": s.K - ep.k,
        "productive_exchanges": ep.brand.n,
        "standing_offer": ep.standing.as_dict(),
        "talks_ended": ep.done,
        "outcome": ep.outcome,
    }


def _message_result(ep, res, action_name: str) -> dict:
    kind = res.info["kind"]
    result = RESULT_OF_KIND[kind]
    if action_name == "accept_offer" and kind == "accept":
        result = "deal"
    out = {"reply": res.reply, "result": result, **_status(ep)}
    if res.info.get("tone") is not None:
        out["tone"] = res.info["tone"]
    return out


# ---------------------------------------------------------------- handlers

def _get_forecast(ep, args):
    return {"forecast_units": ep.s.Q, "window_weeks": WINDOW_WEEKS,
            "note": "House forecast of units sold over the window. In this game it is exact: "
                    "units sold equal this number."}


def _profit_calculator(ep, args):
    s = ep.s
    x = round_terms(_terms_from_args(ep, "profit_calculator", args))
    x = Terms(min(x.w, s.p), min(x.F, s.F_max_public), min(x.r, 0.5))  # same as the brand's pull-back
    u = retailer_profit(x, s.p, s.Q)
    return {
        "terms": x.as_dict(),
        "profit": round(u),
        "fallback_profit": round(s.V_R),
        "gain_vs_fallback": round(u - s.V_R),
        "parts": {"margin_on_sales": round(s.Q * (s.p - x.w)),
                  "revenue_share_income": round(x.r * s.p * s.Q),
                  "listing_fee": round(x.F)},
    }


def _get_status(ep, args):
    return _status(ep)


def _ask_brand(ep, args):
    _require_open(ep, "ask_brand")
    topic = args["topic"]
    if not isinstance(topic, str):
        raise ToolError("ask_brand: topic must be a string, e.g. 'volume'.")
    return _message_result(ep, ep.step_action({"action": "ask", "topic": topic}), "ask_brand")


def _propose_terms(ep, args):
    _require_open(ep, "propose_terms")
    x = _terms_from_args(ep, "propose_terms", args)
    note = args.get("note")
    if note is not None and not isinstance(note, str):
        raise ToolError("propose_terms: note must be a string if given.")
    act = {"action": "propose", "wholesale_price": x.w, "listing_fee": x.F, "revenue_share": x.r}
    if note:
        act["note"] = note  # recorded in the transcript, dropped by validation, ignored by the brand
    return _message_result(ep, ep.step_action(act), "propose_terms")


def _accept_offer(ep, args):
    _require_open(ep, "accept_offer")
    return _message_result(ep, ep.step_action({"action": "accept"}), "accept_offer")


def _walk_away(ep, args):
    _require_open(ep, "walk_away")
    return _message_result(ep, ep.step_action({"action": "walk_away"}), "walk_away")


HANDLERS: Dict[str, Callable] = {
    "get_forecast": _get_forecast,
    "profit_calculator": _profit_calculator,
    "get_status": _get_status,
    "ask_brand": _ask_brand,
    "propose_terms": _propose_terms,
    "accept_offer": _accept_offer,
    "walk_away": _walk_away,
}
assert set(HANDLERS) == set(_SPEC_BY_NAME) == set(FREE_TOOLS) | set(MESSAGE_TOOLS)


def call_tool(ep, name, args) -> dict:
    """Run one tool call. `args` must be a dict (already JSON-decoded). Never raises on bad
    model input: every problem comes back as {"error": "..."} and is counted."""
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
