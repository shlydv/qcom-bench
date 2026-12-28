"""Fast No-Dice Perfect-Information Reference Planner for the demand environment.

Knows all hidden demand/elasticity/gap/cohort parameters EXCEPT the pre-drawn period demand noise.
Optimizes onboarding subset, per-period prices, promotions, ad allocation, and newsvendor orders
via multi-pass coordinate ascent on exact expected profit, then replays through the public API.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass
from functools import lru_cache
from statistics import NormalDist

from .env import DemandEpisode
from .scenario import (
    COHORT_MAX,
    COHORT_MIN,
    DEMAND_SIGMA,
    GOOD_SERVICE_GAIN,
    GOUGE_CHURN,
    GOUGE_RATIO,
    HOLDING_RATE,
    LIQUIDATION,
    MAX_ONBOARD,
    MAX_PROMO,
    N_SEGMENTS,
    OOS_CHURN,
    PERIODS,
    DemandScenario,
    _expected_intent_by_seg,
)

_ND = NormalDist()


def _newsvendor_order(mean_d: float, on_hand: int, eff_p: float, unit_cost: float,
                      order_cap: int, is_last: bool) -> int:
    if mean_d <= 0.5:
        return 0
    cu = max(0.01, eff_p - unit_cost)
    if is_last:
        co = max(0.01, unit_cost * (1.0 - LIQUIDATION + HOLDING_RATE))
    else:
        # Leftover carries into next period (only holding cost + modest obsolescence risk)
        co = max(0.01, unit_cost * (HOLDING_RATE + 0.08))
    cr = min(0.995, max(0.05, cu / (cu + co)))
    z = _ND.inv_cdf(cr)
    target = mean_d * math.exp(z * DEMAND_SIGMA - 0.5 * DEMAND_SIGMA * DEMAND_SIGMA)
    return max(0, min(order_cap, int(round(target)) - on_hand))


@dataclass(frozen=True)
class DemandPlan:
    onboard: tuple
    period_prices: tuple      # PERIODS dicts
    period_promos: tuple      # PERIODS dicts
    period_ads: tuple         # PERIODS dicts
    period_orders: tuple      # PERIODS dicts (computed dynamically on expected path or executed)
    expected_profit: float
    profit: float             # actual profit when replayed on DemandEpisode (with noise)


def _eval_expected_trajectory(s: DemandScenario, onboard: tuple, prices_by_t: list,
                              promos_by_t: list, ads_by_t: list) -> float:
    active_ids = list(s.active_ids) + list(onboard)
    active_set = set(active_ids)
    ref_p = {sku.pid: sku.base_price for sku in s.skus}
    cohorts = [1.0] * N_SEGMENTS
    total = -sum(s.sku(pid).onboarding_fee for pid in onboard)
    for t in range(1, PERIODS + 1):
        pr = prices_by_t[t - 1]
        pm = promos_by_t[t - 1]
        ad = ads_by_t[t - 1]
        per_sku, _, _ = _expected_intent_by_seg(
            s.skus, active_set, s.seg_base, s.seg_trend, s.seg_elast, s.seg_outside,
            t=t, prices=pr, ref_prices=ref_p, promos=pm, ad_spends=ad,
            ad_scale=s.ad_scale, cohorts=tuple(cohorts),
            festival_period=s.festival_period, festival_uplift=s.festival_uplift_true,
        )
        base_prices = {sku.pid: sku.base_price for sku in s.skus}
        zero_map = {sku.pid: 0.0 for sku in s.skus}
        base_d, _, _ = _expected_intent_by_seg(
            s.skus, active_set, s.seg_base, s.seg_trend, s.seg_elast, s.seg_outside,
            t=t, prices=base_prices, ref_prices=base_prices, promos=zero_map,
            ad_spends=zero_map, ad_scale=s.ad_scale, cohorts=tuple(cohorts),
            festival_period=s.festival_period, festival_uplift=s.festival_uplift_true,
        )
        wg = 0.0
        wb = 0.0
        for pid in active_ids:
            sku = s.sku(pid)
            eff_p = pr[pid] * (1.0 - pm[pid])
            dem = per_sku[pid]
            # Approximate newsvendor expected margin (small safety-buffer friction)
            total += dem * (eff_p - sku.unit_cost) - dem * DEMAND_SIGMA * sku.unit_cost * 0.22
            if t == PERIODS:
                # End-of-season residual risk
                total -= dem * DEMAND_SIGMA * sku.unit_cost * (1.0 - LIQUIDATION) * 0.30
            w_s = max(1.0, base_d[pid])
            wb += w_s
            if eff_p > GOUGE_RATIO * sku.base_price:
                wg += w_s * (eff_p / sku.base_price - GOUGE_RATIO)
            rp = ref_p[pid]
            if eff_p < rp:
                ref_p[pid] = rp + sku.ref_alpha_down * (eff_p - rp)
            else:
                ref_p[pid] = rp + sku.ref_alpha_up * (eff_p - rp)
        total -= sum(ad.values())
        g_exc = wg / max(1.0, wb)
        for g in range(N_SEGMENTS):
            gs = 0.75 if g == 0 else (1.45 if g == 1 else 1.0)
            delta = -GOUGE_CHURN * gs * g_exc
            if g_exc <= 0.01:
                delta += GOOD_SERVICE_GAIN
            cohorts[g] = min(COHORT_MAX, max(COHORT_MIN, cohorts[g] + delta))
    return total


def _allocate_ads_proportional(s: DemandScenario, active_ids: list, t: int,
                               prices: dict, promos: dict, ref_p: dict, cohorts: list) -> dict:
    """Water-filling approximation for concave log ad spend across SKUs."""
    active_set = set(active_ids)
    zero_map = {pid: 0.0 for pid in active_ids}
    base_d, _, _ = _expected_intent_by_seg(
        s.skus, active_set, s.seg_base, s.seg_trend, s.seg_elast, s.seg_outside,
        t=t, prices=prices, ref_prices=ref_p, promos=promos, ad_spends=zero_map,
        ad_scale=s.ad_scale, cohorts=tuple(cohorts),
        festival_period=s.festival_period, festival_uplift=s.festival_uplift_true,
    )
    scores = {}
    for pid in active_ids:
        sku = s.sku(pid)
        eff_p = prices[pid] * (1.0 - promos[pid])
        unit_m = max(0.0, eff_p - sku.unit_cost)
        scores[pid] = max(0.0, base_d[pid] * unit_m * sku.ad_gain)
    tot_s = sum(scores.values())
    if tot_s <= 1e-6:
        return zero_map
    # Assign in chunks of 5% of budget to the SKU with best marginal profit gain
    ads = {pid: 0.0 for pid in active_ids}
    steps = 10
    chunk = s.ad_budget / steps
    for _ in range(steps):
        best_pid = None
        best_mg = 0.0
        for pid in active_ids:
            sku = s.sku(pid)
            mg = scores[pid] / (s.ad_scale + ads[pid]) - 1.0
            if mg > best_mg:
                best_mg = mg
                best_pid = pid
        if best_pid is None:
            break
        ads[best_pid] = round(ads[best_pid] + chunk, 2)
    # Fix rounding so sum <= budget
    over = sum(ads.values()) - s.ad_budget
    if over > 0:
        for pid in active_ids:
            if ads[pid] >= over:
                ads[pid] = round(ads[pid] - over, 2)
                break
    return ads


def _optimize_subset(s: DemandScenario, onboard: tuple) -> tuple:
    active_ids = list(s.active_ids) + list(onboard)
    prices_by_t = [{pid: s.sku(pid).base_price for pid in active_ids} for _ in range(PERIODS)]
    promos_by_t = [{pid: 0.0 for pid in active_ids} for _ in range(PERIODS)]
    ads_by_t = [{pid: 0.0 for pid in active_ids} for _ in range(PERIODS)]

    # Initialize ads using baseline margins
    ref_p = {sku.pid: sku.base_price for sku in s.skus}
    for t in range(1, PERIODS + 1):
        ads_by_t[t - 1] = _allocate_ads_proportional(
            s, active_ids, t, prices_by_t[t - 1], promos_by_t[t - 1], ref_p, [1.0] * N_SEGMENTS
        )

    best_val = _eval_expected_trajectory(s, onboard, prices_by_t, promos_by_t, ads_by_t)
    # Fast coordinate search over price multipliers for each SKU (shared base multiplier then per-period tweak)
    mult_grid = (0.78, 0.86, 0.93, 1.0, 1.06, 1.12, 1.17, 1.24, 1.32, 1.40)
    for pid in active_ids:
        sku = s.sku(pid)
        best_p = prices_by_t[0][pid]
        for mult in mult_grid:
            cand = round(min(sku.max_price, max(sku.min_price, sku.base_price * mult)), 2)
            for ti in range(PERIODS):
                prices_by_t[ti][pid] = cand
            val = _eval_expected_trajectory(s, onboard, prices_by_t, promos_by_t, ads_by_t)
            if val > best_val + 1e-6:
                best_val = val
                best_p = cand
        for ti in range(PERIODS):
            prices_by_t[ti][pid] = best_p

    # Re-optimize ads once after price optimization
    ref_p = {sku.pid: sku.base_price for sku in s.skus}
    for t in range(1, PERIODS + 1):
        cand_ads = _allocate_ads_proportional(
            s, active_ids, t, prices_by_t[t - 1], promos_by_t[t - 1], ref_p, [1.0] * N_SEGMENTS
        )
        old_ads = ads_by_t[t - 1]
        ads_by_t[t - 1] = cand_ads
        val = _eval_expected_trajectory(s, onboard, prices_by_t, promos_by_t, ads_by_t)
        if val > best_val + 1e-6:
            best_val = val
        else:
            ads_by_t[t - 1] = old_ads

    # Test selective festival / final-period promos on high-lift SKUs
    for ti in (s.festival_period - 1, PERIODS - 1):
        for pid in active_ids:
            old_pm = promos_by_t[ti][pid]
            for pm in (0.10, 0.18):
                promos_by_t[ti][pid] = pm
                val = _eval_expected_trajectory(s, onboard, prices_by_t, promos_by_t, ads_by_t)
                if val > best_val + 1e-6:
                    best_val = val
                    old_pm = pm
            promos_by_t[ti][pid] = old_pm

    return best_val, prices_by_t, promos_by_t, ads_by_t


def execute_demand_plan(s: DemandScenario, onboard: tuple, prices_by_t: list,
                        promos_by_t: list, ads_by_t: list) -> tuple[float, list]:
    ep = DemandEpisode(s)
    for pid in onboard:
        ep.onboard_sku(pid)
    active_set = set(ep.active_ids)
    orders_log = []
    for t in range(1, PERIODS + 1):
        pr = prices_by_t[t - 1]
        pm = promos_by_t[t - 1]
        ad = ads_by_t[t - 1]
        per_sku, _, _ = _expected_intent_by_seg(
            s.skus, active_set, s.seg_base, s.seg_trend, s.seg_elast, s.seg_outside,
            t=t, prices=pr, ref_prices=ep.ref_price, promos=pm, ad_spends=ad,
            ad_scale=s.ad_scale, cohorts=tuple(ep.cohorts),
            festival_period=s.festival_period, festival_uplift=s.festival_uplift_true,
        )
        orders = {}
        for pid in ep.active_ids:
            sku = s.sku(pid)
            eff_p = pr[pid] * (1.0 - pm[pid])
            orders[pid] = _newsvendor_order(
                per_sku[pid], ep.stock[pid], eff_p, sku.unit_cost, sku.order_cap, is_last=(t == PERIODS)
            )
        ep.submit_period(prices=pr, promos=pm, ad_spends=ad, orders=orders)
        orders_log.append(orders)
    return ep.profit, orders_log


@lru_cache(maxsize=512)
def _plan_cached(seed: int) -> DemandPlan:
    s = _CACHE_SCENARIOS.get(seed)
    if s is None:
        from .scenario import generate
        s = generate(seed)
    return _compute_plan(s)


_CACHE_SCENARIOS: dict[int, DemandScenario] = {}


def _compute_plan(s: DemandScenario) -> DemandPlan:
    # Evaluate all feasible onboarding subsets (<= 11)
    candidates = [()]
    for r in range(1, MAX_ONBOARD + 1):
        for comb in itertools.combinations(s.gap_ids, r):
            # Only consider rising_hit or niche_ok first, skip obvious bad combos if slow
            candidates.append(comb)

    best_subset = ()
    best_eval = -1e18
    best_cfg = None
    # Quick screen with base prices
    zero_t = [{pid: 0.0 for pid in s.sku_ids} for _ in range(PERIODS)]
    base_t = [{pid: s.sku(pid).base_price for pid in s.sku_ids} for _ in range(PERIODS)]
    scored_subsets = []
    for sub in candidates:
        sc_val = _eval_expected_trajectory(s, sub, base_t, zero_t, zero_t)
        scored_subsets.append((sc_val, sub))
    scored_subsets.sort(reverse=True)
    for _, sub in scored_subsets[:4]:
        ev, pr, pm, ad = _optimize_subset(s, sub)
        if ev > best_eval:
            best_eval = ev
            best_subset = sub
            best_cfg = (pr, pm, ad)

    pr, pm, ad = best_cfg
    actual_profit, orders_log = execute_demand_plan(s, best_subset, pr, pm, ad)
    return DemandPlan(
        onboard=best_subset,
        period_prices=tuple(pr),
        period_promos=tuple(pm),
        period_ads=tuple(ad),
        period_orders=tuple(orders_log),
        expected_profit=best_eval,
        profit=actual_profit,
    )


def plan_demand(s: DemandScenario) -> DemandPlan:
    # Check if scenario matches default generate(seed) (continual mode builds custom scenarios)
    _CACHE_SCENARIOS[s.seed] = s
    # Avoid stale cache across continual worlds with the same seed number
    return _compute_plan_keyed(s)


_PLAN_MEMO: dict[tuple, DemandPlan] = {}


def _compute_plan_keyed(s: DemandScenario) -> DemandPlan:
    key = (
        s.seed,
        s.seg_base,
        s.festival_period,
        round(s.festival_uplift_true, 5),
        tuple((sku.pid, sku.base_appeal, sku.trend, sku.gap_type, sku.base_price) for sku in s.skus),
    )
    if key in _PLAN_MEMO:
        return _PLAN_MEMO[key]
    if len(_PLAN_MEMO) > 512:
        _PLAN_MEMO.clear()
    plan = _compute_plan(s)
    _PLAN_MEMO[key] = plan
    return plan


def score_demand(ep: DemandEpisode) -> float:
    return ep.result()["score"]
