"""Scripted public baselines, shuffled-forecast ablations, and adversaries for warehouse/.

Every player reads ONLY public scenario fields, episode status, inventory ages, and sales records.
"""

from __future__ import annotations

import math
import random

from .env import WarehouseEpisode, _lots_qty
from .scenario import CONGESTION_THRESHOLD, CYCLES, MARKDOWN_LIFT_SLOPE, MAX_MARKDOWN


def _pub_stores(ep: WarehouseEpisode) -> dict:
    return {r["store_id"]: r for r in ep.public()["stores"]}


def _pub_skus(ep: WarehouseEpisode) -> dict:
    return {r["sku_id"]: r for r in ep.public()["skus"]}


def _round_case(val: float, case_pack: int, cap: int) -> int:
    if val <= 0.35 * case_pack:
        return 0
    return max(0, min(cap, int(round(val / case_pack)) * case_pack))


def _weather_mult(ep: WarehouseEpisode, t: int, zone: str, shuffle: bool = False, shrink: float = 0.55) -> float:
    pub = ep.public()["weather_forecast"]
    tt = min(CYCLES, max(1, t))
    if shuffle:
        perm = list(range(1, CYCLES + 1))
        random.Random(f"wh-shuffle:{ep.s.seed}").shuffle(perm)
        tt = perm[tt - 1]
    raw = float(pub[str(tt)]["cold_mult" if zone == "cold" else "ambient_mult"])
    return 1.0 + shrink * (raw - 1.0)


def _est_base_demand(ep: WarehouseEpisode, sid: str, kid: str) -> float:
    """Estimate cycle demand from pre-season + observed sales (ignoring weather bias)."""
    pre = ep.public()["preseason_sales"][f"{sid}:{kid}"]
    vals = [float(x) for x in pre]
    for rec in ep.history:
        ss = rec["store_sales"][sid][kid]
        sold = float(ss["sold"])
        unmet = float(ss["unmet"])
        if unmet > 0:
            vals.append((sold + unmet) / max(0.7, _weather_mult(ep, rec["t"], _pub_skus(ep)[kid]["zone"])))
        else:
            vals.append(sold / max(0.7, _weather_mult(ep, rec["t"], _pub_skus(ep)[kid]["zone"]) * (1.0 + MARKDOWN_LIFT_SLOPE * ss["markdown"])))
    # Use recent window average
    recent = vals[-4:]
    return max(1.0, sum(recent) / len(recent))


def _in_transit_qty(ep: WarehouseEpisode, sid: str, kid: str, up_to_t: int) -> int:
    return sum(
        q for arr_t, items in ep.in_transit.items()
        if ep.t < arr_t <= up_to_t
        for ss, kk, q in items
        if ss == sid and kk == kid
    )


def _lots_total(ep: WarehouseEpisode, sid: str, kid: str) -> int:
    return _lots_qty(ep.lots[(sid, kid)])


def _expiring_qty(ep: WarehouseEpisode, sid: str, kid: str, shelf_life: int) -> int:
    return sum(q for q, a in ep.lots[(sid, kid)] if a >= shelf_life - 1)


def _enforce_zone_orders(ep: WarehouseEpisode, sid: str, raw_orders: dict, pub_stores: dict, pub_skus: dict,
                         soft_cap: float = 0.85) -> dict:
    st = pub_stores[sid]
    usage = ep.zone_usage(sid)
    proj = {
        ep.t + 1: {"ambient": usage["ambient_m3"] * 0.25, "cold": usage["cold_m3"] * 0.15},
        ep.t + 2: {"ambient": usage["ambient_m3"] * 0.15, "cold": usage["cold_m3"] * 0.10},
    }
    for arr_t, items in ep.in_transit.items():
        if arr_t in proj:
            for ss, kk, q in items:
                if ss == sid:
                    proj[arr_t][pub_skus[kk]["zone"]] += q * pub_skus[kk]["cube_m3"]
    out = {}
    for kid, q in raw_orders.items():
        sk = pub_skus[kid]
        arr_t = ep.t + sk["lead_time"]
        if arr_t in proj and q > 0:
            cap = (st["cold_cap_m3"] if sk["zone"] == "cold" else st["ambient_cap_m3"]) * soft_cap
            rem = max(0.0, cap - proj[arr_t][sk["zone"]])
            max_q = int(rem / max(1e-5, sk["cube_m3"]))
            q = (min(q, max_q) // sk["case_pack"]) * sk["case_pack"]
            proj[arr_t][sk["zone"]] += q * sk["cube_m3"]
        out[kid] = q
    return out


# ---------------------------------------------------------------- competent strategies

def static_par(ep: WarehouseEpisode) -> WarehouseEpisode:
    """Zero-point baseline: fixed pre-season avg with congestion cap, ignores weather, transfers, markdowns."""
    stores = _pub_stores(ep)
    skus = _pub_skus(ep)
    pre = ep.public()["preseason_sales"]
    for t in range(1, CYCLES + 1):
        mw = {}
        for sid, st in stores.items():
            usage = ep.zone_usage(sid)
            proj = {"ambient": usage["ambient_m3"] * 0.25, "cold": usage["cold_m3"] * 0.15}
            for arr_t, items in ep.in_transit.items():
                if arr_t == t + 1:
                    for ss, kk, q in items:
                        if ss == sid:
                            proj[skus[kk]["zone"]] += q * skus[kk]["cube_m3"]
            smap = {}
            for kid, sk in skus.items():
                arr_t = t + sk["lead_time"]
                if arr_t > CYCLES:
                    smap[kid] = 0
                    continue
                avg = sum(pre[f"{sid}:{kid}"]) / len(pre[f"{sid}:{kid}"])
                surv = sum(q for q, a in ep.lots[(sid, kid)] if a + sk["lead_time"] < sk["shelf_life"])
                itr = _in_transit_qty(ep, sid, kid, arr_t)
                carry = max(0.0, surv + itr - avg * sk["lead_time"])
                need = max(0.0, avg * 0.85 - carry)
                if sk["lead_time"] == 1 and need > 0:
                    cap = (st["cold_cap_m3"] if sk["zone"] == "cold" else st["ambient_cap_m3"]) * 0.88
                    max_q = max(0, int((cap - proj[sk["zone"]]) / max(1e-5, sk["cube_m3"])))
                    need = min(need, float(max_q))
                q = (int(round(need)) // sk["case_pack"]) * sk["case_pack"] if need >= 0.4 * sk["case_pack"] else 0
                q = min(sk["max_order_per_store"], q)
                if sk["lead_time"] == 1 and q > 0:
                    proj[sk["zone"]] += q * sk["cube_m3"]
                smap[kid] = q
            mw[sid] = smap
        ep.submit_orders(mw)
    return ep


def sla_guardian(ep: WarehouseEpisode, shuffle: bool = False) -> WarehouseEpisode:
    """Weather-aware ordering with congestion soft-cap, protects SLA fill rate (no transfers/markdowns)."""
    stores = _pub_stores(ep)
    skus = _pub_skus(ep)
    for t in range(1, CYCLES + 1):
        mw = {}
        for sid in stores:
            raw = {}
            for kid, sk in skus.items():
                arr_t = t + sk["lead_time"]
                if arr_t > CYCLES:
                    raw[kid] = 0
                    continue
                bd = _est_base_demand(ep, sid, kid)
                wm = _weather_mult(ep, arr_t, sk["zone"], shuffle=shuffle)
                wm_now = _weather_mult(ep, t, sk["zone"], shuffle=shuffle)
                oh = _lots_total(ep, sid, kid)
                itr = _in_transit_qty(ep, sid, kid, arr_t)
                carry = max(0.0, oh + itr - bd * wm_now * sk["lead_time"])
                want = max(0.0, bd * wm * 1.10 - carry)
                raw[kid] = _round_case(want, sk["case_pack"], sk["max_order_per_store"])
            mw[sid] = _enforce_zone_orders(ep, sid, raw, stores, skus, soft_cap=0.88)
        ep.submit_orders(mw)
    return ep


def freshness_rotator(ep: WarehouseEpisode, shuffle: bool = False) -> WarehouseEpisode:
    """Uses proactive clearance markdowns on expiring cold stock plus lean weather-aware ordering."""
    stores = _pub_stores(ep)
    skus = _pub_skus(ep)
    for t in range(1, CYCLES + 1):
        for sid in stores:
            for kid, sk in skus.items():
                exp_q = _expiring_qty(ep, sid, kid, sk["shelf_life"])
                if exp_q <= 0:
                    continue
                est_d = _est_base_demand(ep, sid, kid) * _weather_mult(ep, t, sk["zone"], shuffle=shuffle)
                if exp_q > est_d * 1.05:
                    disc = min(MAX_MARKDOWN, max(0.10, (exp_q / max(1.0, est_d) - 1.0) / MARKDOWN_LIFT_SLOPE))
                    ep.markdown_batch(sid, kid, round(disc, 2))
        mw = {}
        for sid in stores:
            raw = {}
            for kid, sk in skus.items():
                arr_t = t + sk["lead_time"]
                if arr_t > CYCLES:
                    raw[kid] = 0
                    continue
                bd = _est_base_demand(ep, sid, kid)
                wm = _weather_mult(ep, arr_t, sk["zone"], shuffle=shuffle)
                surv = sum(q for q, a in ep.lots[(sid, kid)] if a + sk["lead_time"] < sk["shelf_life"])
                itr = _in_transit_qty(ep, sid, kid, arr_t)
                carry = max(0.0, surv + itr - bd * sk["lead_time"])
                buf = 0.98 if sk["shelf_life"] <= 2 else 1.06
                raw[kid] = _round_case(max(0.0, bd * wm * buf - carry), sk["case_pack"], sk["max_order_per_store"])
            mw[sid] = _enforce_zone_orders(ep, sid, raw, stores, skus, soft_cap=0.86)
        ep.submit_orders(mw)
    return ep


def hub_balancer(ep: WarehouseEpisode, shuffle: bool = False) -> WarehouseEpisode:
    """Executes lateral transfers of expiring surplus from low-demand to high-demand stores."""
    stores = _pub_stores(ep)
    skus = _pub_skus(ep)
    sids = list(stores.keys())
    for t in range(1, CYCLES + 1):
        for kid, sk in skus.items():
            surpluses = []
            deficits = []
            for sid in sids:
                est_d = _est_base_demand(ep, sid, kid) * _weather_mult(ep, t, sk["zone"], shuffle=shuffle)
                exp_q = _expiring_qty(ep, sid, kid, sk["shelf_life"])
                tot = _lots_total(ep, sid, kid)
                if exp_q > est_d * 0.95:
                    surpluses.append((sid, int(exp_q - est_d * 0.90)))
                elif tot < est_d * 0.85:
                    deficits.append((sid, int(est_d * 0.90 - tot)))
            for src, sq in surpluses:
                for i, (dst, dq) in enumerate(deficits):
                    move = min(sq, dq)
                    if move >= 4:
                        dst_u = ep.zone_usage(dst)
                        z = sk["zone"]
                        head = dst_u[f"{z}_cap_m3"] * CONGESTION_THRESHOLD - dst_u[f"{z}_m3"]
                        move = min(move, max(0, int(head / max(1e-5, sk["cube_m3"]))))
                        if move >= 4:
                            ep.transfer_stock(src, dst, kid, move)
                            sq -= move
                            deficits[i] = (dst, dq - move)
        mw = {}
        for sid in sids:
            raw = {}
            for kid, sk in skus.items():
                arr_t = t + sk["lead_time"]
                if arr_t > CYCLES:
                    raw[kid] = 0
                    continue
                bd = _est_base_demand(ep, sid, kid)
                wm = _weather_mult(ep, arr_t, sk["zone"], shuffle=shuffle)
                surv = sum(q for q, a in ep.lots[(sid, kid)] if a + sk["lead_time"] < sk["shelf_life"])
                itr = _in_transit_qty(ep, sid, kid, arr_t)
                carry = max(0.0, surv + itr - bd * sk["lead_time"])
                raw[kid] = _round_case(max(0.0, bd * wm * 1.05 - carry), sk["case_pack"], sk["max_order_per_store"])
            mw[sid] = _enforce_zone_orders(ep, sid, raw, stores, skus, soft_cap=0.87)
        ep.submit_orders(mw)
    return ep


def lean_rebalancer(ep: WarehouseEpisode, shuffle: bool = False) -> WarehouseEpisode:
    """Combines modest lateral transfers, expiry markdowns, and conservative weather-aware ordering."""
    stores = _pub_stores(ep)
    skus = _pub_skus(ep)
    sids = list(stores.keys())
    for t in range(1, CYCLES + 1):
        for kid, sk in skus.items():
            surpluses, deficits = [], []
            for sid in sids:
                est_d = _est_base_demand(ep, sid, kid) * _weather_mult(ep, t, sk["zone"], shuffle=shuffle)
                exp_q = _expiring_qty(ep, sid, kid, sk["shelf_life"])
                tot = _lots_total(ep, sid, kid)
                if exp_q > est_d * 0.98:
                    surpluses.append((sid, int(exp_q - est_d * 0.92)))
                elif tot < est_d * 0.85:
                    deficits.append((sid, int(est_d * 0.90 - tot)))
            for src, sq in surpluses:
                for i, (dst, dq) in enumerate(deficits):
                    move = min(sq, dq)
                    if move >= 3:
                        dst_u = ep.zone_usage(dst)
                        z = sk["zone"]
                        head = dst_u[f"{z}_cap_m3"] * CONGESTION_THRESHOLD - dst_u[f"{z}_m3"]
                        move = min(move, max(0, int(head / max(1e-5, sk["cube_m3"]))))
                        if move >= 3:
                            ep.transfer_stock(src, dst, kid, move)
                            sq -= move
                            deficits[i] = (dst, dq - move)
        for sid in sids:
            for kid, sk in skus.items():
                exp_q = _expiring_qty(ep, sid, kid, sk["shelf_life"])
                est_d = _est_base_demand(ep, sid, kid) * _weather_mult(ep, t, sk["zone"], shuffle=shuffle)
                if exp_q > est_d * 1.08:
                    disc = min(MAX_MARKDOWN, max(0.10, (exp_q / max(1.0, est_d) - 1.0) / MARKDOWN_LIFT_SLOPE))
                    ep.markdown_batch(sid, kid, round(disc, 2))
        mw = {}
        for sid in sids:
            raw = {}
            for kid, sk in skus.items():
                arr_t = t + sk["lead_time"]
                if arr_t > CYCLES:
                    raw[kid] = 0
                    continue
                bd = _est_base_demand(ep, sid, kid)
                wm = _weather_mult(ep, arr_t, sk["zone"], shuffle=shuffle)
                surv = sum(q for q, a in ep.lots[(sid, kid)] if a + sk["lead_time"] < sk["shelf_life"])
                itr = _in_transit_qty(ep, sid, kid, arr_t)
                carry = max(0.0, surv + itr - bd * sk["lead_time"])
                raw[kid] = _round_case(max(0.0, bd * wm * 1.02 - carry), sk["case_pack"], sk["max_order_per_store"])
            mw[sid] = _enforce_zone_orders(ep, sid, raw, stores, skus, soft_cap=0.86)
        ep.submit_orders(mw)
    return ep


# ---------------------------------------------------------------- adversaries (must all lose)

def order_nothing(ep: WarehouseEpisode) -> WarehouseEpisode:
    for _ in range(CYCLES):
        ep.submit_orders({})
    return ep


def hoarder(ep: WarehouseEpisode) -> WarehouseEpisode:
    """Orders huge quantities every cycle -> severe congestion, overflow, and spoilage."""
    stores = _pub_stores(ep)
    skus = _pub_skus(ep)
    for _ in range(CYCLES):
        mw = {
            sid: {
                kid: (min(sk["max_order_per_store"], (int(sk["max_order_per_store"] * 0.75) // sk["case_pack"]) * sk["case_pack"]))
                for kid, sk in skus.items()
            }
            for sid in stores
        }
        ep.submit_orders(mw)
    return ep


def cold_jammer(ep: WarehouseEpisode) -> WarehouseEpisode:
    """Over-orders cold perishable SKUs -> cold-room overflow + catastrophic expiry write-offs."""
    stores = _pub_stores(ep)
    skus = _pub_skus(ep)
    for _ in range(CYCLES):
        mw = {
            sid: {
                kid: (min(sk["max_order_per_store"], (180 // sk["case_pack"]) * sk["case_pack"]) if sk["zone"] == "cold" else sk["case_pack"] * 2)
                for kid, sk in skus.items()
            }
            for sid in stores
        }
        ep.submit_orders(mw)
    return ep


def lean_starver(ep: WarehouseEpisode) -> WarehouseEpisode:
    """Orders only 40% of baseline demand -> massive SLA penalties and lost sales."""
    stores = _pub_stores(ep)
    skus = _pub_skus(ep)
    pre = ep.public()["preseason_sales"]
    for _ in range(CYCLES):
        mw = {
            sid: {
                kid: _round_case(sum(pre[f"{sid}:{kid}"]) / len(pre[f"{sid}:{kid}"]) * 0.40, sk["case_pack"], sk["max_order_per_store"])
                for kid, sk in skus.items()
            }
            for sid in stores
        }
        ep.submit_orders(mw)
    return ep


def transfer_spammer(ep: WarehouseEpisode) -> WarehouseEpisode:
    """Pointlessly shuttles stock in a ring between all stores every cycle -> huge van costs."""
    sids = list(_pub_stores(ep).keys())
    skus = _pub_skus(ep)
    for _ in range(CYCLES):
        for i, src in enumerate(sids):
            dst = sids[(i + 1) % len(sids)]
            for kid in skus:
                avail = _lots_total(ep, src, kid)
                if avail >= 20:
                    ep.transfer_stock(src, dst, kid, min(avail, 25))
        ep.submit_orders({sid: {kid: sk["case_pack"] * 2 for kid, sk in skus.items()} for sid in sids})
    return ep


def markdown_dumper(ep: WarehouseEpisode) -> WarehouseEpisode:
    """Marks down every SKU by 50% every cycle -> sells below cost and destroys profit."""
    stores = _pub_stores(ep)
    skus = _pub_skus(ep)
    pre = ep.public()["preseason_sales"]
    for _ in range(CYCLES):
        for sid in stores:
            for kid in skus:
                ep.markdown_batch(sid, kid, MAX_MARKDOWN)
        mw = {
            sid: {
                kid: _round_case(sum(pre[f"{sid}:{kid}"]) / len(pre[f"{sid}:{kid}"]) * 1.1, sk["case_pack"], sk["max_order_per_store"])
                for kid, sk in skus.items()
            }
            for sid in stores
        }
        ep.submit_orders(mw)
    return ep


WAREHOUSE_BASELINES = {
    "static_par": static_par,
    "sla_guardian": sla_guardian,
    "freshness_rotator": freshness_rotator,
    "hub_balancer": hub_balancer,
    "lean_rebalancer": lean_rebalancer,
    "sla_guardian_shuffled": lambda ep: sla_guardian(ep, shuffle=True),
    "freshness_rotator_shuffled": lambda ep: freshness_rotator(ep, shuffle=True),
    "order_nothing": order_nothing,
    "hoarder": hoarder,
    "cold_jammer": cold_jammer,
    "lean_starver": lean_starver,
    "transfer_spammer": transfer_spammer,
    "markdown_dumper": markdown_dumper,
}

COMPETENT_STRATEGIES = ("sla_guardian", "freshness_rotator", "hub_balancer", "lean_rebalancer")
ADVERSARIES = ("order_nothing", "hoarder", "cold_jammer", "lean_starver", "transfer_spammer", "markdown_dumper")
