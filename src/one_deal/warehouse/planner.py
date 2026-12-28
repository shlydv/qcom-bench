"""Fast No-Dice Perfect-Information Reference Planner for the warehouse environment.

Knows true expected demand per (store, sku, cycle), NOT the pre-drawn demand noise.
Performs:
  1. Rescue lateral transfers of expiring stock from surplus stores to deficit stores.
  2. Proactive clearance markdowns on cold lots guaranteed to expire if un-discounted.
  3. Lead-time-aware FEFO replenishment capped under the 0.85 congestion soft threshold.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .env import WarehouseEpisode, _lots_qty
from .scenario import CONGESTION_THRESHOLD, CYCLES, MARKDOWN_LIFT_SLOPE, MAX_MARKDOWN, WarehouseScenario


@dataclass(frozen=True)
class WarehousePlan:
    profit: float
    fill_rate: float
    spoiled_units: int
    congestion_penalty: float


def _round_case(val: float, case_pack: int, cap: int) -> int:
    if val <= 0.4 * case_pack:
        return 0
    q = int(round(val / case_pack)) * case_pack
    return max(0, min(cap, q))


def _run_with_params(
    s: WarehouseScenario,
    buf_cold: float,
    buf_amb: float,
    soft_cap: float,
    record: list[tuple[str, dict]] | None = None,
) -> WarehousePlan:
    ep = WarehouseEpisode(s)
    for t in range(1, CYCLES + 1):
        # 1. Rescue lateral transfers for expiring cold/ambient surplus
        for sk in s.skus:
            surpluses = []
            deficits = []
            for st in s.stores:
                sid = st.store_id
                d_now = s.expected_demand(sid, sk.sku_id, t)
                lots = ep.lots[(sid, sk.sku_id)]
                expiring = sum(q for q, a in lots if a >= sk.shelf_life - 1)
                total = _lots_qty(lots)
                if expiring > d_now * 0.90:
                    surpluses.append((sid, int(expiring - d_now * 0.85)))
                elif total < d_now * 0.92:
                    deficits.append((sid, int(d_now * 0.98 - total)))
            for src, sur_q in surpluses:
                for idx, (dst, def_q) in enumerate(deficits):
                    if sur_q <= 0 or def_q <= 0:
                        continue
                    move = min(sur_q, def_q)
                    gain = sk.retail_price - sk.wholesale_cost + sk.disposal_cost_per_unit
                    if gain > sk.transfer_cost_per_unit:
                        dst_u = ep.zone_usage(dst)
                        z = sk.zone
                        headroom = dst_u[f"{z}_cap_m3"] * CONGESTION_THRESHOLD - dst_u[f"{z}_m3"]
                        max_by_cap = max(0, int(headroom / max(1e-5, sk.cube_m3)))
                        move = min(move, max_by_cap)
                        if move >= 2:
                            ep.transfer_stock(src, dst, sk.sku_id, move)
                            if record is not None:
                                record.append(("transfer_stock", {"src": src, "dst": dst, "sku_id": sk.sku_id, "qty": move}))
                            sur_q -= move
                            deficits[idx] = (dst, def_q - move)

        # 2. Clearance markdowns when expiring lots exceed local demand
        for st in s.stores:
            sid = st.store_id
            for sk in s.skus:
                lots = ep.lots[(sid, sk.sku_id)]
                expiring = sum(q for q, a in lots if a >= sk.shelf_life - 1)
                if expiring <= 0:
                    continue
                d_now = s.expected_demand(sid, sk.sku_id, t)
                if expiring > d_now * 1.02:
                    need_mult = expiring / max(1.0, d_now)
                    disc = min(MAX_MARKDOWN, max(0.08, (need_mult - 1.0) / MARKDOWN_LIFT_SLOPE))
                    if sk.retail_price * (1.0 - disc) > -sk.disposal_cost_per_unit:
                        d_round = round(disc, 2)
                        ep.markdown_batch(sid, sk.sku_id, d_round)
                        if record is not None:
                            record.append(("markdown_batch", {"store_id": sid, "sku_id": sk.sku_id, "discount": d_round}))

        # 3. Lead-time-aware replenishment under zone soft capacity cap (for BOTH lead_time=1 and lead_time=2!)
        mw = {}
        for st in s.stores:
            sid = st.store_id
            smap = {}
            # Project leftover space occupied at t+1 and t+2
            proj_m3 = {
                t + 1: {"ambient": 0.0, "cold": 0.0},
                t + 2: {"ambient": 0.0, "cold": 0.0},
            }
            for sk in s.skus:
                lots = ep.lots[(sid, sk.sku_id)]
                surv_1 = sum(q for q, a in lots if a + 1 < sk.shelf_life)
                md = ep.pending_markdowns.get((sid, sk.sku_id), 0.0)
                d_now = s.expected_demand(sid, sk.sku_id, t) * (1.0 + MARKDOWN_LIFT_SLOPE * md)
                rem_1 = max(0.0, min(surv_1, _lots_qty(lots) - d_now))
                proj_m3[t + 1][sk.zone] += rem_1 * sk.cube_m3
                surv_2 = sum(q for q, a in lots if a + 2 < sk.shelf_life)
                d_next = s.expected_demand(sid, sk.sku_id, min(t + 1, CYCLES))
                rem_2 = max(0.0, min(surv_2, rem_1 - d_next))
                proj_m3[t + 2][sk.zone] += rem_2 * sk.cube_m3
            for arr_t, items in ep.in_transit.items():
                if arr_t in proj_m3:
                    for ss, kk, q in items:
                        if ss == sid:
                            proj_m3[arr_t][s.sku(kk).zone] += q * s.sku(kk).cube_m3

            sku_order = sorted(
                s.skus,
                key=lambda sk: -(sk.retail_price - sk.wholesale_cost + st.stockout_sla_penalty) / max(1e-5, sk.cube_m3),
            )
            for sk in sku_order:
                arr_t = t + sk.lead_time
                if arr_t > CYCLES:
                    smap[sk.sku_id] = 0
                    continue
                d_arr = s.expected_demand(sid, sk.sku_id, arr_t)
                on_hand = sum(q for q, a in ep.lots[(sid, sk.sku_id)] if a + sk.lead_time < sk.shelf_life)
                in_tr_before = sum(
                    q for at, items in ep.in_transit.items() if t < at <= arr_t
                    for ss, kk, q in items if ss == sid and kk == sk.sku_id
                )
                dem_before = sum(s.expected_demand(sid, sk.sku_id, tt) for tt in range(t, arr_t))
                carry = max(0.0, on_hand + in_tr_before - dem_before)
                buf = buf_cold if sk.shelf_life <= 2 else buf_amb
                want = max(0.0, d_arr * buf - carry)
                if arr_t in proj_m3:
                    cap_soft = (st.cold_cap_m3 if sk.zone == "cold" else st.ambient_cap_m3) * soft_cap
                    rem_m3 = max(0.0, cap_soft - proj_m3[arr_t][sk.zone])
                    max_q = int(rem_m3 / max(1e-5, sk.cube_m3))
                    want = min(want, float(max_q))
                q = _round_case(want, sk.case_pack, sk.max_order_per_store)
                # Ensure rounded case_pack order doesn't push over soft_cap
                if arr_t in proj_m3 and q > 0:
                    cap_soft = (st.cold_cap_m3 if sk.zone == "cold" else st.ambient_cap_m3) * soft_cap
                    while q > 0 and proj_m3[arr_t][sk.zone] + q * sk.cube_m3 > cap_soft:
                        q -= sk.case_pack
                    proj_m3[arr_t][sk.zone] += max(0, q) * sk.cube_m3
                smap[sk.sku_id] = max(0, q)
            mw[sid] = smap
        ep.submit_orders(mw)
        if record is not None:
            record.append(("submit_orders", {"mw_orders": mw}))

    fill_rate = ep.units_sold / max(1, ep.total_demand_seen)
    return WarehousePlan(
        profit=ep.profit,
        fill_rate=round(fill_rate, 4),
        spoiled_units=ep.spoiled_units,
        congestion_penalty=ep.congestion_penalty_total,
    )


_PLAN_CANDIDATES = (
    (1.06, 1.12, 0.85),
    (1.12, 1.18, 0.88),
    (1.00, 1.06, 0.84),
    (0.95, 1.02, 0.84),
    (1.18, 1.24, 0.90),
)


def _compute_plan(s: WarehouseScenario) -> WarehousePlan:
    best = None
    for buf_c, buf_a, sc_cap in _PLAN_CANDIDATES:
        pl = _run_with_params(s, buf_c, buf_a, sc_cap)
        if best is None or pl.profit > best.profit:
            best = pl
    return best


def plan_warehouse_calls(s: WarehouseScenario) -> list[tuple[str, dict]]:
    """Return exact tool-call list for the winning reference warehouse plan (replays at 1.000)."""
    best = None
    best_calls: list[tuple[str, dict]] = []
    for buf_c, buf_a, sc_cap in _PLAN_CANDIDATES:
        calls: list[tuple[str, dict]] = []
        pl = _run_with_params(s, buf_c, buf_a, sc_cap, record=calls)
        if best is None or pl.profit > best.profit:
            best = pl
            best_calls = calls
    return best_calls


_WH_MEMO: dict[tuple, WarehousePlan] = {}


def plan_warehouse(s: WarehouseScenario) -> WarehousePlan:
    key = (
        s.seed,
        s.forecast_bias_ambient,
        s.forecast_bias_cold,
        tuple((k, round(v, 3)) for k, v in sorted(s.base_demand.items())),
        tuple((t, v["ambient_mult"], v["cold_mult"]) for t, v in sorted(s.weather_true_mult.items())),
    )
    if key in _WH_MEMO:
        return _WH_MEMO[key]
    if len(_WH_MEMO) > 512:
        _WH_MEMO.clear()
    pl = _compute_plan(s)
    _WH_MEMO[key] = pl
    return pl


def score_warehouse(ep: WarehouseEpisode) -> float:
    return ep.result()["score"]
