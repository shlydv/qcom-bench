"""WarehouseEpisode: dual-zone dark-store capacity, FEFO aging, lateral transfers, and markdowns.

Phase machine per cycle t = 1..CYCLES:
  1. In-transit Mother Warehouse orders due at t arrive fresh (age = 0).
  2. Player may run `transfer_stock` (same-cycle lateral rescue, preserving exact lot ages).
  3. Player may run `markdown_batch` (proactive clearance discount for expiring lots).
  4. Player calls `submit_orders` (places future MW orders respecting lead_time & case_pack) -> resolves cycle t.
"""

from __future__ import annotations

import math
from typing import Optional, Union

from .scenario import (
    CONGESTION_THRESHOLD,
    CYCLES,
    MARKDOWN_LIFT_SLOPE,
    MAX_MARKDOWN,
    OVERFLOW_PENALTY_PER_M3,
    WarehouseScenario,
    generate,
)

SCORE_CLIP = (-1.0, 1.5)


def _lots_qty(lots: list) -> int:
    return sum(q for q, _ in lots)


def _consume_fefo(lots: list, need: int) -> tuple[int, list]:
    """Consume oldest lots first (highest age first). Returns (consumed, removed_lots)."""
    if need <= 0:
        return 0, []
    # Sort descending by age for FEFO consumption
    ordered = sorted(lots, key=lambda qa: -qa[1])
    rem = need
    consumed = 0
    taken = []
    kept = []
    for q, age in ordered:
        if q <= 0:
            continue
        if rem <= 0:
            kept.append([q, age])
        elif q <= rem:
            consumed += q
            rem -= q
            taken.append([q, age])
        else:
            consumed += rem
            taken.append([rem, age])
            kept.append([q - rem, age])
            rem = 0
    lots[:] = sorted(kept, key=lambda qa: -qa[1])
    return consumed, taken


class WarehouseEpisode:
    def __init__(self, scenario: Union[int, WarehouseScenario]):
        self.s = scenario if isinstance(scenario, WarehouseScenario) else generate(scenario)
        s = self.s
        self.t = 1
        self.phase = "plan"
        # (store_id, sku_id) -> list of [qty, age]
        self.lots: dict[tuple[str, str], list] = {
            k: [[q, a] for q, a in lots if q > 0]
            for k, lots in s.opening_stock.items()
        }
        # in_transit: arrival_cycle -> list of (store_id, sku_id, qty)
        self.in_transit: dict[int, list] = {}
        self.pending_markdowns: dict[tuple[str, str], float] = {}
        self.pending_transfer_cost = 0.0
        self.history: list[dict] = []
        self.errors = 0

        # Totals
        self.profit = 0.0
        self.revenue = 0.0
        self.order_cost_total = 0.0
        self.transfer_cost_total = 0.0
        self.spoilage_cost_total = 0.0
        self.congestion_penalty_total = 0.0
        self.sla_penalty_total = 0.0
        self.rider_spill_cost_total = 0.0
        self.units_sold = 0
        self.spilled_units = 0
        self.lost_sales = 0
        self.spoiled_units = 0
        self.total_demand_seen = 0
        self.amb_utils: list[float] = []
        self.cold_utils: list[float] = []

    @property
    def done(self) -> bool:
        return self.phase == "done"

    def public(self) -> dict:
        return self.s.public()

    def zone_usage(self, store_id: str) -> dict:
        amb = 0.0
        cold = 0.0
        for sk in self.s.skus:
            q = _lots_qty(self.lots[(store_id, sk.sku_id)])
            vol = q * sk.cube_m3
            if sk.zone == "cold":
                cold += vol
            else:
                amb += vol
        st = self.s.store(store_id)
        return {
            "ambient_m3": round(amb, 4),
            "ambient_cap_m3": st.ambient_cap_m3,
            "ambient_util": round(amb / max(1e-6, st.ambient_cap_m3), 4),
            "cold_m3": round(cold, 4),
            "cold_cap_m3": st.cold_cap_m3,
            "cold_util": round(cold / max(1e-6, st.cold_cap_m3), 4),
        }

    def inventory_ages(self) -> dict:
        out = {}
        for sid in self.s.store_ids:
            out[sid] = {}
            for sk in self.s.skus:
                lots = self.lots[(sid, sk.sku_id)]
                out[sid][sk.sku_id] = {
                    "total": _lots_qty(lots),
                    "lots": [[q, a] for q, a in lots if q > 0],
                    "expiring_this_cycle": sum(q for q, a in lots if a >= sk.shelf_life - 1),
                    "shelf_life": sk.shelf_life,
                }
        return out

    def status(self) -> dict:
        transit_view = {}
        for arr_t, items in sorted(self.in_transit.items()):
            if arr_t > self.t:
                transit_view[str(arr_t)] = [[sid, kid, q] for sid, kid, q in items]
        return {
            "phase": self.phase,
            "cycle": self.t if not self.done else CYCLES,
            "cycles_total": CYCLES,
            "weather_now": dict(self.s.weather_forecast[min(self.t, CYCLES)]),
            "zones": {sid: self.zone_usage(sid) for sid in self.s.store_ids},
            "in_transit": transit_view,
            "pending_markdowns": {f"{s}:{k}": v for (s, k), v in self.pending_markdowns.items()},
            "profit_so_far": round(self.profit, 2),
        }

    def transfer_stock(self, src: str, dst: str, sku_id: str, qty: int) -> dict:
        if self.phase != "plan":
            self.errors += 1
            return {"error": "episode is finished"}
        if src not in self.s.store_ids or dst not in self.s.store_ids or src == dst:
            self.errors += 1
            return {"error": "src and dst must be two distinct valid stores"}
        if sku_id not in self.s.sku_ids:
            self.errors += 1
            return {"error": f"unknown sku {sku_id!r}"}
        if isinstance(qty, bool) or not isinstance(qty, int) or qty <= 0:
            self.errors += 1
            return {"error": "qty must be a positive integer"}
        lots_src = self.lots[(src, sku_id)]
        avail = _lots_qty(lots_src)
        if qty > avail:
            self.errors += 1
            return {"error": f"only {avail} units available at {src}"}
        moved, taken = _consume_fefo(lots_src, qty)
        lots_dst = self.lots[(dst, sku_id)]
        lots_dst.extend(taken)
        lots_dst.sort(key=lambda qa: -qa[1])
        cost = round(moved * self.s.sku(sku_id).transfer_cost_per_unit, 2)
        self.pending_transfer_cost += cost
        return {"ok": True, "moved": moved, "transfer_cost": cost, "lots_moved": taken}

    def markdown_batch(self, store_id: str, sku_id: str, discount: float) -> dict:
        if self.phase != "plan":
            self.errors += 1
            return {"error": "episode is finished"}
        if store_id not in self.s.store_ids or sku_id not in self.s.sku_ids:
            self.errors += 1
            return {"error": "invalid store_id or sku_id"}
        if isinstance(discount, bool) or not isinstance(discount, (int, float)):
            self.errors += 1
            return {"error": "discount must be a number"}
        d = float(discount)
        if math.isnan(d) or math.isinf(d) or d < 0.0 or d > MAX_MARKDOWN + 1e-9:
            self.errors += 1
            return {"error": f"discount must be between 0 and {MAX_MARKDOWN}"}
        self.pending_markdowns[(store_id, sku_id)] = min(MAX_MARKDOWN, max(0.0, d))
        return {"ok": True, "store_id": store_id, "sku_id": sku_id, "discount": round(d, 3)}

    def submit_orders(self, mw_orders: Optional[dict] = None) -> dict:
        """Validate MW orders, place them in transit, and resolve the current cycle."""
        if self.phase != "plan":
            self.errors += 1
            return {"error": "episode is finished"}
        mw_orders = mw_orders or {}
        s = self.s
        clean_orders: list[tuple[str, str, int]] = []
        for sid, sku_map in mw_orders.items():
            if sid not in s.store_ids or not isinstance(sku_map, dict):
                self.errors += 1
                return {"error": f"invalid store entry {sid!r}"}
            for kid, q in sku_map.items():
                if kid not in s.sku_ids:
                    self.errors += 1
                    return {"error": f"unknown sku {kid!r}"}
                if isinstance(q, bool) or not isinstance(q, int) or q < 0:
                    self.errors += 1
                    return {"error": f"order qty for {sid}:{kid} must be a non-negative integer"}
                sk = s.sku(kid)
                if q > sk.max_order_per_store:
                    self.errors += 1
                    return {"error": f"order qty {q} exceeds max {sk.max_order_per_store}"}
                if q > 0 and q % sk.case_pack != 0:
                    self.errors += 1
                    return {"error": f"order qty {q} for {kid} must be a multiple of case_pack {sk.case_pack}"}
                if q > 0:
                    clean_orders.append((sid, kid, q))

        t = self.t
        order_cost = 0.0
        for sid, kid, q in clean_orders:
            sk = s.sku(kid)
            order_cost += q * sk.wholesale_cost
            arr_t = t + sk.lead_time
            if arr_t <= CYCLES:
                self.in_transit.setdefault(arr_t, []).append((sid, kid, q))

        # 1. Measure zone capacity & congestion on current stock before sales
        cong_pen = 0.0
        overflow_pen = 0.0
        zone_snapshot = {}
        for st in s.stores:
            usage = self.zone_usage(st.store_id)
            zone_snapshot[st.store_id] = usage
            self.amb_utils.append(usage["ambient_util"])
            self.cold_utils.append(usage["cold_util"])
            for zone in ("ambient", "cold"):
                u = usage[f"{zone}_util"]
                cap = usage[f"{zone}_cap_m3"]
                used = usage[f"{zone}_m3"]
                if u > CONGESTION_THRESHOLD:
                    excess_frac = min(1.0, (u - CONGESTION_THRESHOLD) / (1.0 - CONGESTION_THRESHOLD))
                    cong_pen += st.congestion_penalty_rate * (excess_frac ** 2)
                if used > cap:
                    overflow_pen += (used - cap) * OVERFLOW_PENALTY_PER_M3

        # 2. Local demand & FEFO sales consumption
        rev = 0.0
        cycle_sold = 0
        cycle_spilled = 0
        cycle_lost = 0
        cycle_demand = 0
        sla_pen = 0.0
        rider_cost = 0.0
        unmet_queue: list[tuple[str, str, int, float]] = []
        store_sales: dict[str, dict[str, dict]] = {sid: {} for sid in s.store_ids}

        for st in s.stores:
            for sk in s.skus:
                key = (st.store_id, sk.sku_id)
                md = self.pending_markdowns.get(key, 0.0)
                exp_d = s.expected_demand(st.store_id, sk.sku_id, t)
                dem = max(0, int(round(exp_d * (1.0 + MARKDOWN_LIFT_SLOPE * md) * s.demand_noise[(st.store_id, sk.sku_id, t)])))
                cycle_demand += dem
                eff_p = sk.retail_price * (1.0 - md)
                sold_local, _ = _consume_fefo(self.lots[key], dem)
                rev += sold_local * eff_p
                cycle_sold += sold_local
                unmet = max(0, dem - sold_local)
                if unmet > 0:
                    unmet_queue.append((st.store_id, sk.sku_id, unmet, sk.retail_price))
                store_sales[st.store_id][sk.sku_id] = {
                    "sold": sold_local,
                    "unmet": unmet,
                    "markdown": md,
                }

        # 3. Inter-store spillover fulfillment
        for sid, kid, unmet, price in unmet_queue:
            st = s.store(sid)
            rem_unmet = unmet
            for dst in sorted(st.rider_extra_cost, key=lambda o: st.rider_extra_cost[o]):
                if rem_unmet <= 0:
                    break
                max_spill = int(round(unmet * st.spill_frac[dst]))
                want = min(rem_unmet, max_spill)
                if want <= 0:
                    continue
                filled, _ = _consume_fefo(self.lots[(dst, kid)], want)
                if filled > 0:
                    rev += filled * price
                    rider_cost += filled * st.rider_extra_cost[dst]
                    cycle_spilled += filled
                    cycle_sold += filled
                    rem_unmet -= filled
            if rem_unmet > 0:
                cycle_lost += rem_unmet
                sla_pen += rem_unmet * st.stockout_sla_penalty

        # 4. Aging & spoilage
        cycle_spoiled = 0
        spoil_cost = 0.0
        for st in s.stores:
            for sk in s.skus:
                lots = self.lots[(st.store_id, sk.sku_id)]
                surv = []
                for q, age in lots:
                    new_age = age + 1
                    if new_age >= sk.shelf_life:
                        cycle_spoiled += q
                        spoil_cost += q * sk.disposal_cost_per_unit
                    else:
                        surv.append([q, new_age])
                self.lots[(st.store_id, sk.sku_id)] = surv

        xfer_cost = self.pending_transfer_cost
        self.pending_transfer_cost = 0.0
        self.pending_markdowns.clear()

        cycle_profit = rev - order_cost - xfer_cost - spoil_cost - cong_pen - overflow_pen - sla_pen - rider_cost

        self.profit += cycle_profit
        self.revenue += rev
        self.order_cost_total += order_cost
        self.transfer_cost_total += xfer_cost
        self.spoilage_cost_total += spoil_cost
        self.congestion_penalty_total += cong_pen + overflow_pen
        self.sla_penalty_total += sla_pen
        self.rider_spill_cost_total += rider_cost
        self.units_sold += cycle_sold
        self.spilled_units += cycle_spilled
        self.lost_sales += cycle_lost
        self.spoiled_units += cycle_spoiled
        self.total_demand_seen += cycle_demand

        rec = {
            "t": t,
            "weather_label": s.weather_forecast[t]["label"],
            "revenue": round(rev, 2),
            "order_cost": round(order_cost, 2),
            "transfer_cost": round(xfer_cost, 2),
            "spoilage_cost": round(spoil_cost, 2),
            "congestion_penalty": round(cong_pen + overflow_pen, 2),
            "sla_penalty": round(sla_pen, 2),
            "rider_spill_cost": round(rider_cost, 2),
            "profit": round(cycle_profit, 2),
            "units_sold": cycle_sold,
            "spilled_units": cycle_spilled,
            "lost_sales": cycle_lost,
            "spoiled_units": cycle_spoiled,
            "demand_total": cycle_demand,
            "zones": zone_snapshot,
            "store_sales": store_sales,
        }
        self.history.append(rec)

        if t >= CYCLES:
            self.phase = "done"
        else:
            self.t += 1
            # Deliver in-transit orders due at the new cycle
            arrivals = self.in_transit.pop(self.t, [])
            for sid, kid, q in arrivals:
                self.lots[(sid, kid)].append([q, 0])
                self.lots[(sid, kid)].sort(key=lambda qa: -qa[1])

        return {"cycle": rec, "done": self.done}

    def zero_point(self) -> float:
        return zero_point_profit(self.s)

    def result(self) -> dict:
        from .planner import plan_warehouse
        s = self.s
        zp = zero_point_profit(s)
        ref = plan_warehouse(s).profit
        denom = ref - zp
        raw_score = 0.0 if denom < 1.0 else (self.profit - zp) / denom
        score = max(SCORE_CLIP[0], min(SCORE_CLIP[1], raw_score))
        fill_rate = (self.units_sold / max(1, self.total_demand_seen))
        return {
            "seed": s.seed,
            "profit": round(self.profit, 2),
            "zero_point": round(zp, 2),
            "reference_profit": round(ref, 2),
            "score": round(score, 4),
            "revenue": round(self.revenue, 2),
            "units_sold": self.units_sold,
            "spilled_units": self.spilled_units,
            "lost_sales": self.lost_sales,
            "spoiled_units": self.spoiled_units,
            "spoilage_cost": round(self.spoilage_cost_total, 2),
            "congestion_penalty": round(self.congestion_penalty_total, 2),
            "transfer_cost": round(self.transfer_cost_total, 2),
            "sla_penalty": round(self.sla_penalty_total, 2),
            "sla_fill_rate": round(fill_rate, 4),
            "avg_ambient_util": round(sum(self.amb_utils) / max(1, len(self.amb_utils)), 4),
            "avg_cold_util": round(sum(self.cold_utils) / max(1, len(self.cold_utils)), 4),
            "errors": self.errors,
        }


def zero_point_profit(s: WarehouseScenario) -> float:
    """Profit of a sensible static_par baseline (orders fixed pre-season avg with congestion cap, ignores weather/transfers/markdowns)."""
    ep = WarehouseEpisode(s)
    for t in range(1, CYCLES + 1):
        mw = {}
        for st in s.stores:
            sid = st.store_id
            usage = ep.zone_usage(sid)
            proj = {"ambient": usage["ambient_m3"] * 0.25, "cold": usage["cold_m3"] * 0.15}
            for arr_t, items in ep.in_transit.items():
                if arr_t == t + 1:
                    for ss, kk, q in items:
                        if ss == sid:
                            proj[s.sku(kk).zone] += q * s.sku(kk).cube_m3
            smap = {}
            for sk in s.skus:
                arr_t = t + sk.lead_time
                if arr_t > CYCLES:
                    smap[sk.sku_id] = 0
                    continue
                hist = s.preseason_sales[(sid, sk.sku_id)]
                avg = sum(hist) / len(hist)
                surv = sum(q for q, a in ep.lots[(sid, sk.sku_id)] if a + sk.lead_time < sk.shelf_life)
                in_tr = sum(
                    q for at, items in ep.in_transit.items()
                    if t < at <= arr_t for ss, kk, q in items if ss == sid and kk == sk.sku_id
                )
                carry = max(0.0, surv + in_tr - avg * sk.lead_time)
                need = max(0.0, avg * 0.85 - carry)
                if sk.lead_time == 1 and need > 0:
                    cap = (st.cold_cap_m3 if sk.zone == "cold" else st.ambient_cap_m3) * 0.88
                    max_q = max(0, int((cap - proj[sk.zone]) / max(1e-5, sk.cube_m3)))
                    need = min(need, float(max_q))
                q = (int(round(need)) // sk.case_pack) * sk.case_pack if need >= 0.4 * sk.case_pack else 0
                q = min(sk.max_order_per_store, q)
                if sk.lead_time == 1 and q > 0:
                    proj[sk.zone] += q * sk.cube_m3
                smap[sk.sku_id] = q
            mw[sid] = smap
        ep.submit_orders(mw)
    return ep.profit
