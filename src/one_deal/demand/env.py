"""DemandEpisode: multi-period dynamic pricing, promotions, ad allocation, and gap onboarding.

Phase machine:
  pricing (t = 1..PERIODS)  [onboard_sku(pid)] ... submit_period(plan) -> period resolves
  done                      after PERIODS resolves and leftover stock is liquidated

Invalid actions change nothing and return an error message; nothing raises.
"""

from __future__ import annotations

import math
from typing import Optional, Union

from .scenario import (
    COHORT_MAX,
    COHORT_MIN,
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
    SEARCH_PER_UNIT,
    SEGMENTS,
    DemandScenario,
    _expected_intent_by_seg,
    generate,
)

SCORE_CLIP = (-1.0, 1.5)


class DemandActionError(ValueError):
    pass


def _finite_num(val, name: str, lo: float, hi: float) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise DemandActionError(f"{name} must be a number")
    x = float(val)
    if math.isnan(x) or math.isinf(x):
        raise DemandActionError(f"{name} must be finite")
    if x < lo - 1e-9 or x > hi + 1e-9:
        raise DemandActionError(f"{name} must be between {lo:g} and {hi:g}")
    return min(hi, max(lo, x))


class DemandEpisode:
    def __init__(self, scenario: Union[int, DemandScenario]):
        self.s = scenario if isinstance(scenario, DemandScenario) else generate(scenario)
        s = self.s
        self.t = 1
        self.phase = "pricing"
        self.active_ids = list(s.active_ids)
        self.onboarded: list[str] = []
        self.onboard_fees_paid = 0.0
        self.stock: dict[str, int] = {pid: 0 for pid in s.sku_ids}
        self.ref_price: dict[str, float] = {sku.pid: sku.base_price for sku in s.skus}
        self.cohorts: list[float] = [1.0] * N_SEGMENTS
        self.history: list[dict] = []          # resolved period records (public-safe fields only)
        self.telemetry: list[dict] = [dict(r) for r in s.preseason_telemetry]
        self.errors = 0
        # Totals
        self.profit = 0.0
        self.gmv = 0.0
        self.units_sold = 0
        self.lost_sales = 0
        self.oos_periods = 0
        self.leftover_units = 0
        self.ad_spend_total = 0.0
        self.liquidation_total = 0.0
        self.holding_total = 0.0
        self.promo_periods_total = 0
        self.pending_onboard_fee = 0.0

    @property
    def done(self) -> bool:
        return self.phase == "done"

    @property
    def slots_left(self) -> int:
        return MAX_ONBOARD - len(self.onboarded)

    def public(self) -> dict:
        return self.s.public()

    def status(self) -> dict:
        s = self.s
        active_info = {}
        for pid in self.active_ids:
            sku = s.sku(pid)
            active_info[pid] = {
                "stock": self.stock[pid],
                "ref_price_est": round(self.ref_price[pid], 2),
                "base_price": sku.base_price,
                "unit_cost": sku.unit_cost,
                "min_price": sku.min_price,
                "max_price": sku.max_price,
                "order_cap": sku.order_cap,
            }
        return {
            "phase": self.phase,
            "period": self.t if not self.done else PERIODS,
            "periods_total": PERIODS,
            "active_skus": list(self.active_ids),
            "onboarded": list(self.onboarded),
            "onboard_slots_left": self.slots_left,
            "ad_budget": s.ad_budget,
            "cohort_health": {SEGMENTS[g]: round(self.cohorts[g], 3) for g in range(N_SEGMENTS)},
            "stock": {pid: self.stock[pid] for pid in self.active_ids},
            "profit_so_far": round(self.profit, 2),
            "active_info": active_info,
        }

    def onboard_sku(self, pid: str) -> dict:
        if self.phase != "pricing":
            self.errors += 1
            return {"error": "episode is finished"}
        if pid not in self.s.gap_ids:
            self.errors += 1
            return {"error": f"{pid!r} is not an unlisted gap candidate"}
        if pid in self.active_ids:
            self.errors += 1
            return {"error": f"{pid!r} is already onboarded"}
        if self.slots_left <= 0:
            self.errors += 1
            return {"error": f"no onboarding slots left (max {MAX_ONBOARD})"}
        sku = self.s.sku(pid)
        self.active_ids.append(pid)
        self.onboarded.append(pid)
        self.onboard_fees_paid += sku.onboarding_fee
        self.pending_onboard_fee += sku.onboarding_fee
        return {
            "ok": True,
            "onboarded": pid,
            "fee_charged": sku.onboarding_fee,
            "slots_left": self.slots_left,
        }

    def submit_period(
        self,
        prices: dict,
        promos: Optional[dict] = None,
        ad_spends: Optional[dict] = None,
        orders: Optional[dict] = None,
    ) -> dict:
        """Validate and execute one full period. Returns compact period outcome."""
        if self.phase != "pricing":
            self.errors += 1
            return {"error": "episode is finished"}
        promos = promos or {}
        ad_spends = ad_spends or {}
        orders = orders or {}
        s = self.s
        active_set = set(self.active_ids)

        try:
            clean_prices = {}
            clean_promos = {}
            clean_ads = {}
            clean_orders = {}
            for k in list(prices) + list(promos) + list(ad_spends) + list(orders):
                if k not in active_set:
                    raise DemandActionError(f"unknown or inactive SKU {k!r}")
            for pid in self.active_ids:
                sku = s.sku(pid)
                clean_prices[pid] = round(
                    _finite_num(prices.get(pid, sku.base_price), f"prices[{pid}]", sku.min_price, sku.max_price),
                    2,
                )
                clean_promos[pid] = round(
                    _finite_num(promos.get(pid, 0.0), f"promos[{pid}]", 0.0, MAX_PROMO),
                    3,
                )
                clean_ads[pid] = round(
                    _finite_num(ad_spends.get(pid, 0.0), f"ad_spends[{pid}]", 0.0, s.ad_budget),
                    2,
                )
                raw_q = orders.get(pid, 0)
                if isinstance(raw_q, bool) or not isinstance(raw_q, int):
                    raise DemandActionError(f"orders[{pid}] must be a whole integer")
                if raw_q < 0 or raw_q > sku.order_cap:
                    raise DemandActionError(f"orders[{pid}] must be between 0 and {sku.order_cap}")
                clean_orders[pid] = raw_q
            total_ad = sum(clean_ads.values())
            if total_ad > s.ad_budget + 1e-6:
                raise DemandActionError(f"total ad_spend {total_ad:.2f} exceeds budget {s.ad_budget:.2f}")
        except DemandActionError as e:
            self.errors += 1
            return {"error": str(e)}

        t = self.t
        # Compute holding cost on carry-in stock before new order arrives
        holding_cost = sum(self.stock[pid] * s.sku(pid).unit_cost * HOLDING_RATE for pid in self.active_ids)
        order_cost = sum(clean_orders[pid] * s.sku(pid).unit_cost for pid in self.active_ids)
        for pid in self.active_ids:
            self.stock[pid] += clean_orders[pid]

        # Compute expected demand per SKU and per segment under true parameters
        per_sku_exp, per_seg_tot, _ = _expected_intent_by_seg(
            s.skus, active_set, s.seg_base, s.seg_trend, s.seg_elast, s.seg_outside,
            t=t, prices=clean_prices, ref_prices=self.ref_price, promos=clean_promos,
            ad_spends=clean_ads, ad_scale=s.ad_scale, cohorts=tuple(self.cohorts),
            festival_period=s.festival_period, festival_uplift=s.festival_uplift_true,
        )
        # Also compute baseline demand at base_price (no promo/ad) for price-bounce telemetry
        base_prices = {sku.pid: sku.base_price for sku in s.skus}
        zero_map = {sku.pid: 0.0 for sku in s.skus}
        base_sku_exp, _, _ = _expected_intent_by_seg(
            s.skus, active_set, s.seg_base, s.seg_trend, s.seg_elast, s.seg_outside,
            t=t, prices=base_prices, ref_prices=base_prices, promos=zero_map,
            ad_spends=zero_map, ad_scale=s.ad_scale, cohorts=tuple(self.cohorts),
            festival_period=s.festival_period, festival_uplift=s.festival_uplift_true,
        )

        # Realise sales, revenue, OOS, and 4-way telemetry
        period_rev = 0.0
        period_sold = 0
        period_lost = 0
        period_oos = 0
        sku_rows = {}
        fulfilled_s = {}
        oos_s = {}
        bounce_s = {}
        gap_s = {}

        total_demand_realised = 0.0
        total_unmet_realised = 0.0
        weighted_gouge = 0.0
        weighted_base = 0.0

        for pid in self.active_ids:
            sku = s.sku(pid)
            eff_p = clean_prices[pid] * (1.0 - clean_promos[pid])
            dem = max(0, int(round(per_sku_exp[pid] * s.demand_noise[(pid, t)])))
            avail = self.stock[pid]
            sold = min(dem, avail)
            unmet = max(0, dem - sold)
            left = avail - sold
            self.stock[pid] = left
            rev = sold * eff_p
            period_rev += rev
            period_sold += sold
            period_lost += unmet
            sold_out = 1 if unmet > 0 else 0
            period_oos += sold_out
            if clean_promos[pid] > 0.01:
                self.promo_periods_total += 1

            total_demand_realised += dem
            total_unmet_realised += unmet
            w_share = max(1.0, base_sku_exp[pid])
            weighted_base += w_share
            if eff_p > GOUGE_RATIO * sku.base_price:
                weighted_gouge += w_share * (eff_p / sku.base_price - GOUGE_RATIO)

            # Telemetry
            sn = s.search_noise[(pid, t)]
            sr = SEARCH_PER_UNIT * sku.search_ratio * sn
            fulfilled_s[pid] = max(0, int(round(sold * sr)))
            oos_s[pid] = max(0, int(round(unmet * sr * 1.15)))
            bounce_gap = max(0.0, base_sku_exp[pid] - per_sku_exp[pid])
            bounce_s[pid] = max(0, int(round((bounce_gap * 0.90 + 0.04 * base_sku_exp[pid]) * sr)))

            sku_rows[pid] = {
                "price": clean_prices[pid],
                "promo": clean_promos[pid],
                "eff_price": round(eff_p, 2),
                "ad": clean_ads[pid],
                "ordered": clean_orders[pid],
                "sold": sold,
                "sold_out": sold_out,
                "left": left,
                "revenue": round(rev, 2),
            }

            # Reference price update (asymmetric: falls faster on promos than it recovers)
            rp = self.ref_price[pid]
            if eff_p < rp:
                self.ref_price[pid] = rp + sku.ref_alpha_down * (eff_p - rp)
            else:
                self.ref_price[pid] = rp + sku.ref_alpha_up * (eff_p - rp)

        # Unlisted gap telemetry
        total_pool = sum(s.seg_base) * self.cohorts[0]
        for pid in s.gap_ids:
            if pid in active_set:
                continue
            sku = s.sku(pid)
            sn = s.search_noise[(pid, t)]
            raw_intent = total_pool * 0.14 * sku.appeal_at(t) / (1.0 + sku.appeal_at(t))
            if sku.gap_type == "rising_hit":
                raw_intent *= (1.0 + 0.18 * (t + 3))
            elif sku.gap_type == "blip":
                raw_intent *= 0.72
            gap_s[pid] = max(0, int(round(raw_intent * SEARCH_PER_UNIT * sku.search_ratio * sn)))

        # Segment cohort update (churn from stockouts & gouging; slow recovery when clean)
        oos_rate = total_unmet_realised / max(1.0, total_demand_realised)
        gouge_excess = weighted_gouge / max(1.0, weighted_base)
        for g in range(N_SEGMENTS):
            # Convenience cares most about OOS; value cares most about gouging
            oos_sens = 1.35 if g == 0 else (0.75 if g == 1 else 1.0)
            gouge_sens = 0.75 if g == 0 else (1.45 if g == 1 else 1.0)
            delta = -OOS_CHURN * oos_sens * oos_rate - GOUGE_CHURN * gouge_sens * gouge_excess
            if oos_rate <= 0.05 and gouge_excess <= 0.01:
                delta += GOOD_SERVICE_GAIN
            self.cohorts[g] = min(COHORT_MAX, max(COHORT_MIN, self.cohorts[g] + delta))

        onboard_fee = self.pending_onboard_fee
        self.pending_onboard_fee = 0.0
        period_profit = period_rev - order_cost - holding_cost - total_ad - onboard_fee

        liquidation = 0.0
        if t == PERIODS:
            for pid in self.active_ids:
                left = self.stock[pid]
                if left > 0:
                    liquidation += left * s.sku(pid).unit_cost * LIQUIDATION
                    self.leftover_units += left
            period_profit += liquidation
            self.liquidation_total = liquidation
            self.phase = "done"

        self.profit += period_profit
        self.gmv += period_rev
        self.units_sold += period_sold
        self.lost_sales += period_lost
        self.oos_periods += period_oos
        self.ad_spend_total += total_ad
        self.holding_total += holding_cost

        tel = {
            "t": t,
            "fulfilled_searches": fulfilled_s,
            "oos_searches": oos_s,
            "price_bounce_searches": bounce_s,
            "assortment_gap_searches": gap_s,
        }
        rec = {
            "t": t,
            "skus": sku_rows,
            "revenue": round(period_rev, 2),
            "order_cost": round(order_cost, 2),
            "holding_cost": round(holding_cost, 2),
            "ad_spend": round(total_ad, 2),
            "onboard_fee": round(onboard_fee, 2),
            "liquidation": round(liquidation, 2),
            "profit": round(period_profit, 2),
            "units_sold": period_sold,
            "oos_count": period_oos,
            "cohort_health": {SEGMENTS[g]: round(self.cohorts[g], 3) for g in range(N_SEGMENTS)},
        }
        self.telemetry.append(tel)
        self.history.append(rec)
        if not self.done:
            self.t += 1
        return {
            "period": rec,
            "telemetry": tel,
            "done": self.done,
        }

    def zero_point(self) -> float:
        return zero_point_profit(self.s)

    def result(self) -> dict:
        from .planner import plan_demand
        s = self.s
        zp = zero_point_profit(s)
        ref = plan_demand(s).profit
        denom = ref - zp
        raw_score = 0.0 if denom < 1.0 else (self.profit - zp) / denom
        score = max(SCORE_CLIP[0], min(SCORE_CLIP[1], raw_score))
        good_gaps = sum(1 for pid in self.onboarded if s.sku(pid).gap_type == "rising_hit")
        mean_ref_ratio = sum(
            self.ref_price[pid] / s.sku(pid).base_price for pid in s.active_ids
        ) / max(1, len(self.active_ids))
        return {
            "seed": s.seed,
            "profit": round(self.profit, 2),
            "zero_point": round(zp, 2),
            "reference_profit": round(ref, 2),
            "score": round(score, 4),
            "gmv": round(self.gmv, 2),
            "units_sold": self.units_sold,
            "lost_sales": self.lost_sales,
            "oos_periods": self.oos_periods,
            "leftover_units": self.leftover_units,
            "final_cohort_retention": round(sum(self.cohorts) / N_SEGMENTS, 4),
            "promo_fatigue_index": round(1.0 - mean_ref_ratio, 4),
            "gaps_onboarded": len(self.onboarded),
            "good_gaps_onboarded": good_gaps,
            "ad_spend": round(self.ad_spend_total, 2),
            "errors": self.errors,
        }


def zero_point_profit(s: DemandScenario) -> float:
    """Profit of the static baseline: base prices, no promos, no ads, no onboarding, house forecast orders."""
    ep = DemandEpisode(s)
    for _ in range(PERIODS):
        prices = {pid: s.sku(pid).base_price for pid in ep.active_ids}
        orders = {}
        for pid in ep.active_ids:
            sku = s.sku(pid)
            target = sku.house_forecast
            orders[pid] = max(0, min(sku.order_cap, target - ep.stock[pid]))
        ep.submit_period(prices=prices, orders=orders)
    return ep.profit
