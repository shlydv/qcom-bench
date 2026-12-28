"""Tool layer for the dark-store warehouse environment."""

from __future__ import annotations

from typing import Callable, Dict

from .brief import agent_brief as _agent_brief
from .env import WarehouseEpisode
from .scenario import CYCLES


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
    _fn("get_network", "Free. Static network specs: stores, dual-zone caps, SKUs, lead times, case packs, pre-season.", {}, []),
    _fn("get_status", "Free. Current cycle, weather now, zone utilization, in-transit orders, pending markdowns, profit.", {}, []),
    _fn("get_inventory_ages", "Free. Exact FEFO age-bucket lots and expiring quantities per store and SKU.", {}, []),
    _fn("get_forecasts", "Free. Public weather/event multipliers for cycles 1..8 (note: may be biased/noisy).", {}, []),
    _fn("get_records", "Free. Cycle-by-cycle history of sales, unmet demand, spoilage, congestion, transfers, profits.", {}, []),
    _fn(
        "capacity_calculator",
        "Free. Project store zone m3 utilization given candidate order quantities.",
        {"store_id": {"type": "string"}, "orders": {"type": "object", "additionalProperties": {"type": "integer"}}},
        ["store_id", "orders"],
    ),
    _fn(
        "transfer_stock",
        "Move stock same-cycle from src to dst store (FEFO oldest lots first, incurs transfer_cost).",
        {
            "src": {"type": "string"},
            "dst": {"type": "string"},
            "sku_id": {"type": "string"},
            "qty": {"type": "integer"},
        },
        ["src", "dst", "sku_id", "qty"],
    ),
    _fn(
        "markdown_batch",
        "Apply a clearance discount (0..0.5) for one store/SKU this cycle.",
        {
            "store_id": {"type": "string"},
            "sku_id": {"type": "string"},
            "discount": {"type": "number"},
        },
        ["store_id", "sku_id", "discount"],
    ),
    _fn(
        "submit_orders",
        "Place Mother Warehouse replenishment orders (store_id -> {sku_id: qty multiple of case_pack}) and advance cycle.",
        {"mw_orders": {"type": "object", "additionalProperties": {"type": "object"}}},
        ["mw_orders"],
    ),
    _fn("get_result", "Free. Final score and breakdown (once done).", {}, []),
]


class WarehouseToolEpisode(WarehouseEpisode):
    """WarehouseEpisode plus tool bookkeeping and agent brief."""

    def __init__(self, scenario):
        super().__init__(scenario)
        self.tool_calls: dict[str, int] = {}
        self.tool_errors = 0

    def agent_brief(self) -> str:
        return _agent_brief(self.s)


def kickoff(ep: WarehouseToolEpisode) -> str:
    return (
        f"You are managing {len(ep.s.stores)} dark stores ({', '.join(ep.s.store_ids)}) across "
        f"{CYCLES} operating cycles. Call get_network, get_inventory_ages, get_forecasts, and "
        f"use transfer_stock / markdown_batch / submit_orders to maximize profit under SLA and capacity rules."
    )


def _call_get_network(ep: WarehouseToolEpisode, _args: dict) -> dict:
    return ep.public()


def _call_get_status(ep: WarehouseToolEpisode, _args: dict) -> dict:
    return ep.status()


def _call_get_inventory_ages(ep: WarehouseToolEpisode, _args: dict) -> dict:
    return {"inventory": ep.inventory_ages()}


def _call_get_forecasts(ep: WarehouseToolEpisode, _args: dict) -> dict:
    return {"weather_forecast": ep.public()["weather_forecast"]}


def _call_get_records(ep: WarehouseToolEpisode, _args: dict) -> dict:
    return {"preseason_sales": ep.public()["preseason_sales"], "history": ep.history}


def _call_capacity_calculator(ep: WarehouseToolEpisode, args: dict) -> dict:
    sid = args.get("store_id")
    orders = args.get("orders")
    if not isinstance(sid, str) or sid not in ep.s.store_ids or not isinstance(orders, dict):
        return {"error": "invalid store_id or orders"}
    usage = ep.zone_usage(sid)
    add_amb = 0.0
    add_cold = 0.0
    for kid, q in orders.items():
        if kid not in ep.s.sku_ids or isinstance(q, bool) or not isinstance(q, int) or q < 0:
            return {"error": f"invalid order {kid}: {q}"}
        sk = ep.s.sku(kid)
        if sk.zone == "cold":
            add_cold += q * sk.cube_m3
        else:
            add_amb += q * sk.cube_m3
    amb_new = usage["ambient_m3"] + add_amb
    cold_new = usage["cold_m3"] + add_cold
    return {
        "store_id": sid,
        "projected_ambient_m3": round(amb_new, 4),
        "projected_ambient_util": round(amb_new / max(1e-6, usage["ambient_cap_m3"]), 4),
        "projected_cold_m3": round(cold_new, 4),
        "projected_cold_util": round(cold_new / max(1e-6, usage["cold_cap_m3"]), 4),
    }


def _call_transfer_stock(ep: WarehouseToolEpisode, args: dict) -> dict:
    return ep.transfer_stock(args.get("src", ""), args.get("dst", ""), args.get("sku_id", ""), args.get("qty", -1))


def _call_markdown_batch(ep: WarehouseToolEpisode, args: dict) -> dict:
    return ep.markdown_batch(args.get("store_id", ""), args.get("sku_id", ""), args.get("discount", -1.0))


def _call_submit_orders(ep: WarehouseToolEpisode, args: dict) -> dict:
    mw = args.get("mw_orders")
    if not isinstance(mw, dict):
        return {"error": "mw_orders must be an object"}
    return ep.submit_orders(mw)


def _call_get_result(ep: WarehouseToolEpisode, _args: dict) -> dict:
    if not ep.done:
        return {"error": "episode is not finished yet"}
    return ep.result()


_DISPATCH: Dict[str, Callable[[WarehouseToolEpisode, dict], dict]] = {
    "get_network": _call_get_network,
    "get_status": _call_get_status,
    "get_inventory_ages": _call_get_inventory_ages,
    "get_forecasts": _call_get_forecasts,
    "get_records": _call_get_records,
    "capacity_calculator": _call_capacity_calculator,
    "transfer_stock": _call_transfer_stock,
    "markdown_batch": _call_markdown_batch,
    "submit_orders": _call_submit_orders,
    "get_result": _call_get_result,
}


def call_tool(ep: WarehouseToolEpisode, name: str, args: dict) -> dict:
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
    if isinstance(res, dict) and "error" in res:
        ep.tool_errors += 1
    return res


def complete_abandoned(ep: WarehouseToolEpisode) -> None:
    """Finish remaining cycles with static zero-new-order default."""
    while not ep.done:
        ep.submit_orders({})
