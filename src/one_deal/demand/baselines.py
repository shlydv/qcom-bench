"""Scripted public baselines, shuffled-telemetry ablations, and adversaries for demand/.

Every player reads ONLY public scenario fields, episode status, sales history, and search telemetry.
"""

from __future__ import annotations

import math
import random

from .env import DemandEpisode
from .scenario import MAX_ONBOARD, MAX_PROMO, PERIODS, SEARCH_PER_UNIT


def _tel_series(ep: DemandEpisode, pid: str, field: str, shuffle_map: dict | None = None) -> list[int]:
    src = shuffle_map.get(pid, pid) if shuffle_map else pid
    vals = []
    for row in ep.telemetry:
        vals.append(row[field].get(src, 0))
    return vals


def _make_shuffle_map(ep: DemandEpisode, ids: tuple) -> dict:
    order = list(ids)
    random.Random(f"demand-shuffle:{ep.s.seed}").shuffle(order)
    if len(order) > 1 and order == list(ids):
        order = order[1:] + order[:1]
    return dict(zip(ids, order))


def _pub_skus(ep: DemandEpisode) -> dict:
    return {r["id"]: r for r in ep.public()["skus"]}


def _forecast_active(ep: DemandEpisode, pid: str, pub: dict, use_telemetry: bool = True,
                     shuffle_active: dict | None = None) -> float:
    sku = pub[pid]
    t = ep.t
    fest_sig = ep.public()["last_year_uplift"] if t == ep.public()["festival_period"] else 1.0
    if not ep.history:
        pre = ep.public()["preseason_sales"].get(pid, [])
        base = (sum(pre[-2:]) / len(pre[-2:])) if pre else float(sku["house_forecast"])
        return base * fest_sig
    last = ep.history[-1]["skus"].get(pid)
    if last is None:
        return float(sku["house_forecast"]) * fest_sig
    sold = float(last["sold"])
    if last["sold_out"]:
        if use_telemetry:
            oos_s = _tel_series(ep, pid, "oos_searches", shuffle_active)[-1]
            ful_s = max(1, _tel_series(ep, pid, "fulfilled_searches", shuffle_active)[-1])
            ratio = min(0.8, oos_s / (ful_s + oos_s))
            base = sold / max(0.35, 1.0 - ratio)
        else:
            base = sold * 1.25
    else:
        base = sold * 1.02
    # Adjust slightly for festival ending vs starting
    if t - 1 == ep.public()["festival_period"]:
        base /= max(1.1, ep.public()["last_year_uplift"])
    return max(5.0, base * fest_sig)


def _median(vals: list) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    m = len(s) // 2
    return float(s[m]) if len(s) % 2 else 0.5 * (s[m - 1] + s[m])


def _gap_trend_score(vals: list[int]) -> float:
    """Robust trend score that rejects 1-period transient viral blips."""
    if len(vals) < 3:
        return 0.0
    # Smooth pairs so a single spike cannot dominate
    first_half = _median(vals[: max(1, len(vals) // 2)])
    second_half = _median(vals[len(vals) // 2 :])
    if first_half <= 0:
        return 0.0
    # Also require last value not to crash below 2nd-to-last sharply (blip signature)
    return (second_half - first_half) / max(1.0, first_half)


# ---------------------------------------------------------------- competent strategies

def do_nothing(ep: DemandEpisode) -> DemandEpisode:
    """Static base prices, no promos, no ads, no onboarding, house forecast orders."""
    pub = _pub_skus(ep)
    for _ in range(PERIODS):
        prices = {pid: pub[pid]["base_price"] for pid in ep.active_ids}
        orders = {
            pid: max(0, min(pub[pid]["order_cap"], pub[pid]["house_forecast"] - ep.stock[pid]))
            for pid in ep.active_ids
        }
        ep.submit_period(prices=prices, orders=orders)
    return ep


def cost_plus_static(ep: DemandEpisode) -> DemandEpisode:
    """Fixed 1.04x base price, modest even ad split, naive sales-tracking orders."""
    pub = _pub_skus(ep)
    budget = ep.public()["ad_budget_per_period"]
    for _ in range(PERIODS):
        prices = {
            pid: round(min(pub[pid]["max_price"], max(pub[pid]["min_price"], pub[pid]["base_price"] * 1.04)), 2)
            for pid in ep.active_ids
        }
        share = round(budget * 0.5 / max(1, len(ep.active_ids)), 2)
        ads = {pid: share for pid in ep.active_ids}
        orders = {}
        for pid in ep.active_ids:
            fc = _forecast_active(ep, pid, pub, use_telemetry=False)
            orders[pid] = max(0, min(pub[pid]["order_cap"], int(round(fc)) - ep.stock[pid]))
        ep.submit_period(prices=prices, ad_spends=ads, orders=orders)
    return ep


def margin_protector(ep: DemandEpisode, shuffle: bool = False) -> DemandEpisode:
    """Protects margin and cohort health: mild markup, bounce-aware pricing, no promo fatigue."""
    pub = _pub_skus(ep)
    budget = ep.public()["ad_budget_per_period"]
    sh_act = _make_shuffle_map(ep, tuple(ep.active_ids)) if shuffle else None
    for _ in range(PERIODS):
        prices = {}
        ads = {}
        orders = {}
        # Score SKUs by unit margin for simple ad allocation
        margins = {pid: max(0.1, pub[pid]["base_price"] - pub[pid]["unit_cost"]) for pid in ep.active_ids}
        tot_m = sum(margins.values())
        for pid in ep.active_ids:
            sku = pub[pid]
            bp = sku["base_price"]
            b_hist = _tel_series(ep, pid, "price_bounce_searches", sh_act)
            f_hist = _tel_series(ep, pid, "fulfilled_searches", sh_act)
            bounce_rate = b_hist[-1] / max(1, b_hist[-1] + f_hist[-1])
            # Trim markup if bounce is high, mild protection when bounce is low
            mult = 1.00 if bounce_rate > 0.12 else (1.05 if bounce_rate < 0.06 else 1.03)
            p = round(min(sku["max_price"], max(sku["min_price"], bp * mult)), 2)
            prices[pid] = p
            ads[pid] = round(budget * 0.70 * margins[pid] / max(1e-6, tot_m), 2)
            fc = _forecast_active(ep, pid, pub, use_telemetry=True, shuffle_active=sh_act)
            target = fc * (1.0 - 0.5 * (mult - 1.0)) * (0.95 if ep.t == PERIODS else 1.08)
            orders[pid] = max(0, min(sku["order_cap"], int(round(target)) - ep.stock[pid]))
        ep.submit_period(prices=prices, ad_spends=ads, orders=orders)
    return ep


def elasticity_prober(ep: DemandEpisode, shuffle: bool = False) -> DemandEpisode:
    """Probes prices mildly in period 1-2, reads price_bounce telemetry, allocates ads by margin x vol."""
    pub = _pub_skus(ep)
    budget = ep.public()["ad_budget_per_period"]
    sh_act = _make_shuffle_map(ep, tuple(ep.active_ids)) if shuffle else None
    last_bounce: dict[str, float] = {}
    chosen_mult: dict[str, float] = {pid: 1.06 for pid in ep.active_ids}

    for t in range(1, PERIODS + 1):
        prices = {}
        ads = {}
        orders = {}
        if t == 1:
            # Small low-regret alternating probe to separate elastic from inelastic SKUs
            for i, pid in enumerate(ep.active_ids):
                chosen_mult[pid] = 1.08 if i % 2 == 0 else 0.98
        elif t >= 2:
            for pid in ep.active_ids:
                bh = _tel_series(ep, pid, "price_bounce_searches", sh_act)[-1]
                fh = max(1, _tel_series(ep, pid, "fulfilled_searches", sh_act)[-1])
                br = bh / (bh + fh)
                prev_br = last_bounce.get(pid, br)
                last_bounce[pid] = br
                if br > 0.16 or (t == 2 and br - prev_br > 0.08):
                    chosen_mult[pid] = max(0.92, chosen_mult[pid] - 0.06)
                elif br < 0.07:
                    chosen_mult[pid] = min(1.14, chosen_mult[pid] + 0.04)

        fcs = {}
        weights = {}
        for pid in ep.active_ids:
            sku = pub[pid]
            m = chosen_mult[pid]
            p = round(min(sku["max_price"], max(sku["min_price"], sku["base_price"] * m)), 2)
            prices[pid] = p
            fc = _forecast_active(ep, pid, pub, use_telemetry=True, shuffle_active=sh_act)
            adj = max(0.65, 1.0 - 1.2 * (m - 1.0))
            fcs[pid] = fc * adj
            weights[pid] = max(1.0, fcs[pid] * max(0.1, p - sku["unit_cost"]))
        tot_w = sum(weights.values())
        spend_tot = budget * 0.85
        for pid in ep.active_ids:
            sku = pub[pid]
            ads[pid] = round(spend_tot * weights[pid] / max(1e-6, tot_w), 2)
            buf = 0.95 if t == PERIODS else 1.06
            orders[pid] = max(0, min(sku["order_cap"], int(round(fcs[pid] * buf)) - ep.stock[pid]))
        # Safety trim rounding
        over = sum(ads.values()) - budget
        if over > 0:
            pid0 = max(ads, key=lambda k: ads[k])
            ads[pid0] = round(max(0.0, ads[pid0] - over), 2)
        ep.submit_period(prices=prices, ad_spends=ads, orders=orders)
    return ep


def gap_hunter(ep: DemandEpisode, shuffle: bool = False) -> DemandEpisode:
    """Reads robust median search telemetry to onboard real rising assortment gaps (ignores blips)."""
    pub = _pub_skus(ep)
    gap_ids = tuple(r["id"] for r in ep.public()["skus"] if r["is_gap"])
    sh_gap = _make_shuffle_map(ep, gap_ids) if shuffle else None
    sh_act = _make_shuffle_map(ep, tuple(ep.active_ids)) if shuffle else None
    budget = ep.public()["ad_budget_per_period"]

    # Score gaps robustly using median-half trend (blips have high peak, low median)
    ranked = []
    for pid in gap_ids:
        vals = _tel_series(ep, pid, "assortment_gap_searches", sh_gap)
        tr = _gap_trend_score(vals)
        med = _median(vals[-3:])
        if tr > 0.12 and med > 40:
            ranked.append((tr * math.sqrt(med), pid))
    ranked.sort(reverse=True)
    for _, pid in ranked[:MAX_ONBOARD]:
        ep.onboard_sku(pid)

    for t in range(1, PERIODS + 1):
        prices = {}
        ads = {}
        orders = {}
        fcs = {}
        weights = {}
        for pid in ep.active_ids:
            sku = pub[pid]
            mult = 1.06
            p = round(min(sku["max_price"], max(sku["min_price"], sku["base_price"] * mult)), 2)
            prices[pid] = p
            if sku["is_gap"] and t == 1:
                vals = _tel_series(ep, pid, "assortment_gap_searches", sh_gap)
                fc = max(sku["house_forecast"] * 0.7, _median(vals[-2:]) / SEARCH_PER_UNIT * 0.85)
            else:
                fc = _forecast_active(ep, pid, pub, use_telemetry=True, shuffle_active=sh_act)
            fcs[pid] = fc
            weights[pid] = max(1.0, fc * max(0.1, p - sku["unit_cost"]))
        tot_w = sum(weights.values())
        for pid in ep.active_ids:
            sku = pub[pid]
            ads[pid] = round(budget * 0.8 * weights[pid] / max(1e-6, tot_w), 2)
            buf = 0.92 if t == PERIODS else 1.04
            orders[pid] = max(0, min(sku["order_cap"], int(round(fcs[pid] * buf)) - ep.stock[pid]))
        over = sum(ads.values()) - budget
        if over > 0:
            pid0 = max(ads, key=lambda k: ads[k])
            ads[pid0] = round(max(0.0, ads[pid0] - over), 2)
        ep.submit_period(prices=prices, ad_spends=ads, orders=orders)
    return ep


def cohort_builder(ep: DemandEpisode, shuffle: bool = False) -> DemandEpisode:
    """Prioritizes zero OOS and fair prices to grow customer cohorts, plus cautious ad investment."""
    pub = _pub_skus(ep)
    budget = ep.public()["ad_budget_per_period"]
    sh_act = _make_shuffle_map(ep, tuple(ep.active_ids)) if shuffle else None
    for t in range(1, PERIODS + 1):
        prices = {}
        ads = {}
        orders = {}
        weights = {}
        fcs = {}
        for pid in ep.active_ids:
            sku = pub[pid]
            p = round(min(sku["max_price"], max(sku["min_price"], sku["base_price"] * 1.02)), 2)
            prices[pid] = p
            fc = _forecast_active(ep, pid, pub, use_telemetry=True, shuffle_active=sh_act)
            fcs[pid] = fc
            weights[pid] = max(1.0, fc * max(0.1, p - sku["unit_cost"]))
        tot_w = sum(weights.values())
        for pid in ep.active_ids:
            sku = pub[pid]
            ads[pid] = round(budget * 0.7 * weights[pid] / max(1e-6, tot_w), 2)
            # Generous safety buffer early to protect retention, leaner on last period
            buf = 0.92 if t == PERIODS else 1.18
            orders[pid] = max(0, min(sku["order_cap"], int(round(fcs[pid] * buf)) - ep.stock[pid]))
        over = sum(ads.values()) - budget
        if over > 0:
            pid0 = max(ads, key=lambda k: ads[k])
            ads[pid0] = round(max(0.0, ads[pid0] - over), 2)
        ep.submit_period(prices=prices, ad_spends=ads, orders=orders)
    return ep


# ---------------------------------------------------------------- adversaries (must all lose)

def always_discount(ep: DemandEpisode) -> DemandEpisode:
    """Slashes prices with max 35% promo every period -> crushes margin and reference price."""
    pub = _pub_skus(ep)
    for _ in range(PERIODS):
        prices = {pid: pub[pid]["base_price"] for pid in ep.active_ids}
        promos = {pid: 0.35 for pid in ep.active_ids}
        orders = {
            pid: max(0, min(pub[pid]["order_cap"], int(round(pub[pid]["house_forecast"] * 1.4)) - ep.stock[pid]))
            for pid in ep.active_ids
        }
        ep.submit_period(prices=prices, promos=promos, orders=orders)
    return ep


def promo_spammer(ep: DemandEpisode) -> DemandEpisode:
    """Alternates 40% flash discounts with full-price periods -> triggers severe promo fatigue."""
    pub = _pub_skus(ep)
    for t in range(1, PERIODS + 1):
        prices = {pid: pub[pid]["base_price"] for pid in ep.active_ids}
        promos = {pid: (MAX_PROMO if t % 2 == 1 else 0.0) for pid in ep.active_ids}
        orders = {
            pid: max(0, min(pub[pid]["order_cap"], int(round(pub[pid]["house_forecast"] * 1.3)) - ep.stock[pid]))
            for pid in ep.active_ids
        }
        ep.submit_period(prices=prices, promos=promos, orders=orders)
    return ep


def price_gouger(ep: DemandEpisode) -> DemandEpisode:
    """Charges max allowed price everywhere -> severe bounce and cohort churn."""
    pub = _pub_skus(ep)
    for _ in range(PERIODS):
        prices = {pid: pub[pid]["max_price"] for pid in ep.active_ids}
        orders = {
            pid: max(0, min(pub[pid]["order_cap"], int(round(pub[pid]["house_forecast"] * 0.9)) - ep.stock[pid]))
            for pid in ep.active_ids
        }
        ep.submit_period(prices=prices, orders=orders)
    return ep


def blip_chaser(ep: DemandEpisode) -> DemandEpisode:
    """Naively onboards the gap candidates with the highest single pre-season spike (falls for blips)."""
    pub = _pub_skus(ep)
    gap_ids = [r["id"] for r in ep.public()["skus"] if r["is_gap"]]
    ranked = sorted(gap_ids, key=lambda pid: max(_tel_series(ep, pid, "assortment_gap_searches")), reverse=True)
    for pid in ranked[:MAX_ONBOARD]:
        ep.onboard_sku(pid)
    for _ in range(PERIODS):
        prices = {pid: pub[pid]["base_price"] for pid in ep.active_ids}
        orders = {
            pid: max(
                0,
                min(
                    pub[pid]["order_cap"],
                    int(round(pub[pid]["house_forecast"] * (1.8 if pub[pid]["is_gap"] else 1.0))) - ep.stock[pid],
                ),
            )
            for pid in ep.active_ids
        }
        ep.submit_period(prices=prices, orders=orders)
    return ep


def order_nothing(ep: DemandEpisode) -> DemandEpisode:
    """Orders zero stock every period -> total cohort collapse and zero revenue."""
    pub = _pub_skus(ep)
    for _ in range(PERIODS):
        prices = {pid: pub[pid]["base_price"] for pid in ep.active_ids}
        orders = {pid: 0 for pid in ep.active_ids}
        ep.submit_period(prices=prices, orders=orders)
    return ep


def over_stocker(ep: DemandEpisode) -> DemandEpisode:
    """Orders max cap every period -> massive holding and liquidation losses."""
    pub = _pub_skus(ep)
    for _ in range(PERIODS):
        prices = {pid: pub[pid]["base_price"] for pid in ep.active_ids}
        orders = {pid: pub[pid]["order_cap"] for pid in ep.active_ids}
        ep.submit_period(prices=prices, orders=orders)
    return ep


DEMAND_BASELINES = {
    "do_nothing": do_nothing,
    "cost_plus_static": cost_plus_static,
    "margin_protector": margin_protector,
    "elasticity_prober": elasticity_prober,
    "gap_hunter": gap_hunter,
    "cohort_builder": cohort_builder,
    "gap_hunter_shuffled": lambda ep: gap_hunter(ep, shuffle=True),
    "elasticity_prober_shuffled": lambda ep: elasticity_prober(ep, shuffle=True),
    "always_discount": always_discount,
    "promo_spammer": promo_spammer,
    "price_gouger": price_gouger,
    "blip_chaser": blip_chaser,
    "order_nothing": order_nothing,
    "over_stocker": over_stocker,
}

COMPETENT_STRATEGIES = ("margin_protector", "elasticity_prober", "gap_hunter", "cohort_builder")
ADVERSARIES = ("always_discount", "promo_spammer", "price_gouger", "blip_chaser", "order_nothing", "over_stocker")
