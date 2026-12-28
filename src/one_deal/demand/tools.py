"""Tool layer for the demand & dynamic pricing environment."""

from __future__ import annotations

from typing import Callable, Dict

from .brief import agent_brief as _agent_brief
from .env import DemandEpisode
from .scenario import HOLDING_RATE, LIQUIDATION, MAX_PROMO, PERIODS


def _fn(name: str, description: str, properties: dict, required: list) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
        },
    }


TOOL_SPECS = [
    _fn("get_market", "Free. Static public market facts: SKUs, bounds, fees, ad budget, festival period, pre-season.", {}, []),
    _fn("get_status", "Free. Current phase, period, active SKUs, stock, cohort health, reference price estimates, profit.", {}, []),
    _fn(
        "get_search_telemetry",
        "Free. 4-way search telemetry history (fulfilled, oos, price_bounce, assortment_gap) from pre-season to latest period.",
        {"products": {"type": "array", "items": {"type": "string"}, "description": "Optional SKU filter."}},
        [],
    ),
    _fn("get_sales_history", "Free. Pre-season and in-season sales, prices, promos, ads, stockouts, and profits.", {}, []),
    _fn(
        "margin_calculator",
        "Free. Compute unit margin, holding cost, liquidation recovery, and break-even lift for a SKU price/promo.",
        {
            "sku": {"type": "string"},
            "price": {"type": "number"},
            "promo": {"type": "number"},
            "assumed_units": {"type": "number"},
        },
        ["sku", "price"],
    ),
    _fn(
        "onboard_sku",
        "Free (charges one-time onboarding fee). Add an unlisted gap candidate SKU to your active assortment.",
        {"sku": {"type": "string", "description": "Gap SKU id, e.g. 'G1'."}},
        ["sku"],
    ),
    _fn(
        "submit_period",
        "Validate and execute the current period: set prices, optional promos (0..0.4), optional ad_spends (<= budget), and integer orders.",
        {
            "prices": {"type": "object", "additionalProperties": {"type": "number"}},
            "promos": {"type": "object", "additionalProperties": {"type": "number"}},
            "ad_spends": {"type": "object", "additionalProperties": {"type": "number"}},
            "orders": {"type": "object", "additionalProperties": {"type": "integer"}},
        },
        ["prices", "orders"],
    ),
    _fn("get_result", "Free. Final score and breakdown (once done).", {}, []),
]


class DemandToolEpisode(DemandEpisode):
    """DemandEpisode plus tool bookkeeping and agent brief."""

    def __init__(self, scenario):
        super().__init__(scenario)
        self.tool_calls: dict[str, int] = {}
        self.tool_errors = 0

    def agent_brief(self) -> str:
        return _agent_brief(self.s)


def kickoff(ep: DemandToolEpisode) -> str:
    return (
        f"You are managing {ep.s.category} for {PERIODS} periods with {len(ep.active_ids)} active SKUs "
        f"and {len(ep.s.gap_ids)} gap candidates (up to {ep.slots_left} onboarding slots). "
        f"Festival period is {ep.s.festival_period} (last year uplift {ep.s.last_year_uplift_signal:.2f}x). "
        f"Call get_market, get_search_telemetry, and submit_period when ready."
    )


def _call_get_market(ep: DemandToolEpisode, _args: dict) -> dict:
    return ep.public()


def _call_get_status(ep: DemandToolEpisode, _args: dict) -> dict:
    return ep.status()


def _call_get_search_telemetry(ep: DemandToolEpisode, args: dict) -> dict:
    prods = args.get("products")
    if prods is None:
        return {"telemetry": ep.telemetry}
    if not isinstance(prods, list) or not all(isinstance(x, str) for x in prods):
        return {"error": "products must be a list of strings"}
    filt = set(prods)
    rows = []
    for r in ep.telemetry:
        rows.append({
            "t": r["t"],
            "fulfilled_searches": {k: v for k, v in r["fulfilled_searches"].items() if k in filt},
            "oos_searches": {k: v for k, v in r["oos_searches"].items() if k in filt},
            "price_bounce_searches": {k: v for k, v in r["price_bounce_searches"].items() if k in filt},
            "assortment_gap_searches": {k: v for k, v in r["assortment_gap_searches"].items() if k in filt},
        })
    return {"telemetry": rows}


def _call_get_sales_history(ep: DemandToolEpisode, _args: dict) -> dict:
    return {"preseason_sales": ep.public()["preseason_sales"], "history": ep.history}


def _call_margin_calculator(ep: DemandToolEpisode, args: dict) -> dict:
    pid = args.get("sku")
    if not isinstance(pid, str) or pid not in ep.s.sku_ids:
        return {"error": f"unknown sku {pid!r}"}
    sku = ep.s.sku(pid)
    price = args.get("price")
    promo = args.get("promo", 0.0)
    units = args.get("assumed_units", sku.house_forecast)
    if any(isinstance(x, bool) or not isinstance(x, (int, float)) for x in (price, promo, units)):
        return {"error": "price, promo, and assumed_units must be numbers"}
    if promo < 0 or promo > MAX_PROMO:
        return {"error": f"promo must be between 0 and {MAX_PROMO}"}
    eff_p = float(price) * (1.0 - float(promo))
    unit_m = eff_p - sku.unit_cost
    base_m = sku.base_price - sku.unit_cost
    be_lift = (base_m / unit_m - 1.0) if unit_m > 0.01 else None
    return {
        "sku": pid,
        "eff_price": round(eff_p, 2),
        "unit_cost": sku.unit_cost,
        "unit_margin": round(unit_m, 2),
        "margin_pct": round(unit_m / eff_p, 4) if eff_p > 0 else 0.0,
        "holding_per_unit": round(sku.unit_cost * HOLDING_RATE, 3),
        "liquidation_per_unit": round(sku.unit_cost * LIQUIDATION, 2),
        "projected_gross_profit": round(unit_m * float(units), 2),
        "break_even_volume_lift_vs_base": round(be_lift, 3) if be_lift is not None else None,
    }


def _call_onboard_sku(ep: DemandToolEpisode, args: dict) -> dict:
    pid = args.get("sku")
    if not isinstance(pid, str):
        return {"error": "sku must be a string"}
    return ep.onboard_sku(pid)


def _call_submit_period(ep: DemandToolEpisode, args: dict) -> dict:
    prices = args.get("prices")
    orders = args.get("orders")
    if not isinstance(prices, dict) or not isinstance(orders, dict):
        return {"error": "prices and orders must be objects"}
    promos = args.get("promos", {})
    ads = args.get("ad_spends", {})
    if not isinstance(promos, dict) or not isinstance(ads, dict):
        return {"error": "promos and ad_spends must be objects"}
    return ep.submit_period(prices=prices, promos=promos, ad_spends=ads, orders=orders)


def _call_get_result(ep: DemandToolEpisode, _args: dict) -> dict:
    if not ep.done:
        return {"error": "episode is not finished yet"}
    return ep.result()


_DISPATCH: Dict[str, Callable[[DemandToolEpisode, dict], dict]] = {
    "get_market": _call_get_market,
    "get_status": _call_get_status,
    "get_search_telemetry": _call_get_search_telemetry,
    "get_sales_history": _call_get_sales_history,
    "margin_calculator": _call_margin_calculator,
    "onboard_sku": _call_onboard_sku,
    "submit_period": _call_submit_period,
    "get_result": _call_get_result,
}


def call_tool(ep: DemandToolEpisode, name: str, args: dict) -> dict:
    ep.tool_calls[name] = ep.tool_calls.get(name, 0) + 1
    fn = _DISPATCH.get(name)
    if fn is None:
        ep.tool_errors += 1
        return {"error": f"unknown tool {name!r}"}
    if not isinstance(args, dict):
        ep.tool_errors += 1
        return {"error": "arguments must be a JSON object"}
    spec_props = None
    for t in TOOL_SPECS:
        if t["function"]["name"] == name:
            spec_props = set(t["function"]["parameters"]["properties"].keys())
            break
    extra = set(args.keys()) - (spec_props or set())
    if extra:
        ep.tool_errors += 1
        return {"error": f"unexpected argument(s): {', '.join(sorted(extra))}"}
    res = fn(ep, args)
    if isinstance(res, dict) and "error" in res and name != "onboard_sku" and name != "submit_period":
        # onboard_sku and submit_period already increment ep.errors; keep tool_errors aligned
        ep.tool_errors += 1
    elif isinstance(res, dict) and "error" in res:
        ep.tool_errors += 1
    return res


def complete_abandoned(ep: DemandToolEpisode) -> None:
    """Finish any remaining periods with static do-nothing defaults."""
    pub = {r["id"]: r for r in ep.public()["skus"]}
    while not ep.done:
        prices = {pid: pub[pid]["base_price"] for pid in ep.active_ids}
        orders = {
            pid: max(0, min(pub[pid]["order_cap"], pub[pid]["house_forecast"] - ep.stock[pid]))
            for pid in ep.active_ids
        }
        ep.submit_period(prices=prices, orders=orders)
