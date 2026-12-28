"""Demand scenario: active SKUs, assortment-gap candidates, customer segments, telemetry noise.

Every number comes from random.Random(f"demand:{seed}"): same seed, same scenario. All noise the
game ever uses (realised demand per SKU and period, search noise) is pre-drawn here so every
player faces identical randomness regardless of actions.

Public vs hidden attributes are strictly separated via `public()` and `hidden()`.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, replace

# ---------------------------------------------------------------- shape of the game
PERIODS = 6                 # biweekly periods (12 weeks total)
PRESEASON = 4               # pre-season telemetry periods (t = -3..0)
N_ACTIVE = 8                # stocked SKUs at start
N_GAPS = 4                  # unlisted assortment-gap candidates
MAX_ONBOARD = 2             # at most this many gap candidates may be onboarded
SEGMENTS = ("convenience", "value", "loyal")
N_SEGMENTS = len(SEGMENTS)

# ---------------------------------------------------------------- market and pricing
PRICE_LEVEL = (4.0, 24.0)         # base retail price level, log-uniform
PRICE_BAND = math.log(2.2) / 2
COST_RATIO = (0.48, 0.68)         # unit cost / base retail price
MIN_PRICE_MULT = 0.72             # public floor price as multiple of base_price
MAX_PRICE_MULT = 1.45             # public ceiling price as multiple of base_price
MAX_PROMO = 0.40                  # max discount fraction off set price
GOUGE_RATIO = 1.18                # effective price / base_price above which churn accelerates

DEMAND_LEVEL = (800.0, 3200.0)    # total segment base demand per period (log-uniform)
SEGMENT_SHARES = ((0.28, 0.42), (0.30, 0.45))  # convenience share, value share; loyal = rest
SEGMENT_TREND = (-0.03, 0.04)     # per-period trend of segment size
OUTSIDE_OPTION = (1.6, 3.2)       # outside option strength per segment

FESTIVAL_PERIODS = (2, 3, 4, 5, 6)
FESTIVAL_UPLIFT = (1.28, 1.75)    # true uplift factor in festival period
LAST_YEAR_SIGMA = 0.10            # noise on public last year's uplift

# ---------------------------------------------------------------- products (hidden)
SKU_APPEAL = (0.45, 1.45)
SKU_TREND = (-0.07, 0.08)
FORECAST_SIGMA = 0.14             # noise on public house forecast of active SKUs
# segment-level price elasticity range (convenience, value, loyal)
SEG_ELASTICITY = {
    "convenience": (0.8, 1.7),
    "value": (2.8, 4.8),
    "loyal": (1.6, 2.8),
}
PROMO_LIFT = (0.18, 0.55)         # log-utility boost per 100% promo depth (scaled by promo_pct)
REF_ALPHA_DOWN = (0.35, 0.65)     # how quickly reference price falls after a discount
REF_ALPHA_UP = (0.08, 0.22)       # how slowly reference price recovers after returning up
FATIGUE_SENS = (1.2, 2.8)         # utility penalty per unit of max(0, eff_price/ref_price - 1)

# gap candidate types: rising_hit (good), niche_ok (marginal), blip (trap!)
GAP_TYPES = (("rising_hit", 0.35), ("niche_ok", 0.30), ("blip", 0.35))
GAP_APPEAL = {"rising_hit": (0.95, 1.55), "niche_ok": (0.45, 0.72), "blip": (0.20, 0.38)}
GAP_TREND = {"rising_hit": (0.12, 0.24), "niche_ok": (-0.02, 0.04), "blip": (-0.16, -0.05)}
BLIP_MULT = (2.8, 4.8)            # transient 1-period pre-season search spike on blip SKUs
ONBOARD_FEE_MULT = (1.2, 2.2)     # onboarding fee in units of segment-scaled margin proxy

# ---------------------------------------------------------------- inventory, ads, retention
HOLDING_RATE = 0.025              # per-period holding cost as share of unit cost
LIQUIDATION = 0.30                # share of unit cost recovered on leftover stock at t=PERIODS
ORDER_CAP_MULT = 3.2              # order cap relative to baseline forecast
DEMAND_SIGMA = 0.10               # realised demand lognormal noise sigma
SEARCH_PER_UNIT = 3.5             # public average searches per unit of demand intent
SEARCH_SIGMA = 0.12
AD_BUDGET_SHARE = 0.06            # period ad budget as fraction of baseline gross revenue
AD_SCALE_FRAC = 0.25              # log curve scale = AD_SCALE_FRAC * ad_budget
AD_GAIN = (0.30, 0.60)            # hidden per-SKU responsiveness to ad spend

# cohort dynamics
COHORT_MIN = 0.55
COHORT_MAX = 1.15
OOS_CHURN = 0.20                  # max segment churn penalty from 100% stockout rate
GOUGE_CHURN = 0.25                # sensitivity to effective price exceeding GOUGE_RATIO * base_price
GOOD_SERVICE_GAIN = 0.025         # retention recovery per period when OOS <= 5% and fair price

CATEGORIES = [
    ("daily dairy", ["Whole Milk 1L", "Greek Yogurt", "Salted Butter", "Paneer Fresh", "Cream Cheese",
                     "Buttermilk", "Mozzarella Block", "Flavored Milk", "Kefir Drink", "A2 Curd",
                     "Oat Milk Barista", "Whipped Cream"]),
    ("quick snacks", ["Sea-Salt Chips", "Masala Peanuts", "Roasted Makhana", "Tortilla Nachos",
                      "Protein Bar", "Cheese Popcorn", "Baked Crackers", "Dark Choco Bites",
                      "Korean Ramen", "Chilli Cashews", "Seed Mix", "Rice Cakes"]),
    ("fresh beverages", ["Cold Brew Can", "Sparkling Water", "Mango Juice", "Coconut Water",
                         "Lemon Iced Tea", "Electrolyte Drink", "Kombucha Ginger", "Classic Cola",
                         "Zero Sugar Soda", "Tonic Water", "Matcha Latte", "Aloe Drink"]),
    ("breakfast pantry", ["Rolled Oats", "Peanut Butter", "Honey Granola", "Sourdough Loaf",
                          "Multi-Grain Bread", "Almond Butter", "Chia Seeds", "Muesli Berry",
                          "Pancake Mix", "Strawberry Jam", "Protein Oats", "Maple Syrup"]),
]


def _loguniform(rng: random.Random, lo: float, hi: float) -> float:
    return math.exp(rng.uniform(math.log(lo), math.log(hi)))


def _mean_one(rng: random.Random, sigma: float) -> float:
    return math.exp(rng.gauss(0.0, sigma) - 0.5 * sigma * sigma)


def _round_price(x: float) -> float:
    return round(float(x), 2)


@dataclass(frozen=True)
class DemandSku:
    pid: str
    name: str
    is_gap: bool
    # public
    unit_cost: float
    base_price: float
    min_price: float
    max_price: float
    house_forecast: int           # pre-season baseline estimate (active) or rough guide (gap)
    order_cap: int
    onboarding_fee: float         # 0 for active SKUs
    # hidden
    gap_type: str                 # "active" | "rising_hit" | "niche_ok" | "blip"
    base_appeal: float
    trend: float
    seg_affinity: tuple           # 3 floats summing to ~3.0 (mean 1.0)
    price_elasticity: float       # multiplier on segment elasticities
    promo_lift: float
    ref_alpha_down: float
    ref_alpha_up: float
    fatigue_sens: float
    ad_gain: float
    search_ratio: float           # hidden SKU-level search/intent ratio
    blip_period: int              # 0 if none, else in (-PRESEASON+1..0)
    blip_mult: float

    def appeal_at(self, t: int) -> float:
        step = max(t - 1, -PRESEASON)
        return self.base_appeal * max(0.20, (1.0 + self.trend) ** step)

    def public(self) -> dict:
        return {
            "id": self.pid,
            "name": self.name,
            "is_gap": self.is_gap,
            "unit_cost": self.unit_cost,
            "base_price": self.base_price,
            "min_price": self.min_price,
            "max_price": self.max_price,
            "house_forecast": self.house_forecast,
            "order_cap": self.order_cap,
            "onboarding_fee": self.onboarding_fee,
        }

    def hidden(self) -> dict:
        return {
            "gap_type": self.gap_type,
            "base_appeal": self.base_appeal,
            "trend": self.trend,
            "seg_affinity": self.seg_affinity,
            "price_elasticity": self.price_elasticity,
            "promo_lift": self.promo_lift,
            "ref_alpha_down": self.ref_alpha_down,
            "ref_alpha_up": self.ref_alpha_up,
            "fatigue_sens": self.fatigue_sens,
            "ad_gain": self.ad_gain,
            "search_ratio": self.search_ratio,
            "blip_period": self.blip_period,
            "blip_mult": self.blip_mult,
        }


@dataclass(frozen=True)
class DemandScenario:
    seed: int
    category: str
    skus: tuple                   # tuple[DemandSku, ...] (active first, then gaps)
    # market
    seg_base: tuple               # 3 floats: base demand pool per segment at t=1
    seg_trend: tuple              # 3 floats
    seg_elast: tuple              # 3 floats: baseline price elasticity per segment
    seg_outside: tuple            # 3 floats: outside option strength per segment
    festival_period: int
    festival_uplift_true: float
    last_year_uplift_signal: float
    ad_budget: float
    ad_scale: float
    # pre-drawn noise (never exposed)
    demand_noise: dict            # (pid, t) -> float mean-one multiplier (t in 1..PERIODS)
    search_noise: dict            # (pid, t) -> float mean-one multiplier (t in -PRESEASON+1..PERIODS)
    preseason_telemetry: tuple    # tuple of dicts for t = -PRESEASON+1..0 (public)
    preseason_sales: dict         # pid -> tuple of ints for active SKUs over t = -PRESEASON+1..0

    @property
    def sku_ids(self) -> tuple:
        return tuple(s.pid for s in self.skus)

    @property
    def active_ids(self) -> tuple:
        return tuple(s.pid for s in self.skus if not s.is_gap)

    @property
    def gap_ids(self) -> tuple:
        return tuple(s.pid for s in self.skus if s.is_gap)

    def sku(self, pid: str) -> DemandSku:
        for s in self.skus:
            if s.pid == pid:
                return s
        raise KeyError(f"unknown sku {pid!r}")

    def sku_public(self, pid: str) -> dict:
        return self.sku(pid).public()

    def seg_demand_at(self, g_idx: int, t: int) -> float:
        base = self.seg_base[g_idx] * max(0.5, (1.0 + self.seg_trend[g_idx]) ** (t - 1))
        if t == self.festival_period:
            base *= self.festival_uplift_true
        return base

    def public(self) -> dict:
        return {
            "seed": self.seed,
            "category": self.category,
            "periods": PERIODS,
            "preseason": PRESEASON,
            "segments": list(SEGMENTS),
            "max_onboard": MAX_ONBOARD,
            "max_promo": MAX_PROMO,
            "holding_rate": HOLDING_RATE,
            "liquidation_rate": LIQUIDATION,
            "ad_budget_per_period": self.ad_budget,
            "ad_scale": self.ad_scale,
            "festival_period": self.festival_period,
            "last_year_uplift": self.last_year_uplift_signal,
            "search_per_unit": SEARCH_PER_UNIT,
            "skus": [s.public() for s in self.skus],
            "preseason_telemetry": [dict(r) for r in self.preseason_telemetry],
            "preseason_sales": {pid: list(vals) for pid, vals in self.preseason_sales.items()},
        }

    def hidden(self) -> dict:
        return {
            "seg_base": list(self.seg_base),
            "seg_trend": list(self.seg_trend),
            "seg_elast": list(self.seg_elast),
            "seg_outside": list(self.seg_outside),
            "festival_uplift_true": self.festival_uplift_true,
            "skus": {s.pid: s.hidden() for s in self.skus},
        }


def _expected_intent_by_seg(sc_skus, active_set, seg_base, seg_trend, seg_elast, seg_outside,
                            t: int, prices: dict, ref_prices: dict, promos: dict,
                            ad_spends: dict, ad_scale: float, cohorts: tuple,
                            festival_period: int = 0, festival_uplift: float = 1.0):
    """Compute expected demand per SKU and per segment at base parameters (no noise)."""
    per_sku = {s.pid: 0.0 for s in sc_skus if s.pid in active_set}
    per_seg_total = [0.0] * N_SEGMENTS
    per_seg_sku = [{}, {}, {}]
    for g in range(N_SEGMENTS):
        pool = seg_base[g] * max(0.5, (1.0 + seg_trend[g]) ** (t - 1)) * cohorts[g]
        if t == festival_period:
            pool *= festival_uplift
        exps = {}
        denom = seg_outside[g]
        for s in sc_skus:
            if s.pid not in active_set:
                continue
            p_set = prices[s.pid]
            pr = promos[s.pid]
            eff_p = p_set * (1.0 - pr)
            ref_p = ref_prices[s.pid]
            ad = ad_spends[s.pid]
            p_rel = eff_p / s.base_price - 1.0
            fatigue = max(0.0, eff_p / max(ref_p, 0.05) - 1.0)
            u = (
                math.log(max(s.appeal_at(t), 1e-4))
                + math.log(max(s.seg_affinity[g], 0.05))
                - seg_elast[g] * s.price_elasticity * p_rel
                - s.fatigue_sens * fatigue
                + s.promo_lift * pr
                + s.ad_gain * math.log1p(max(0.0, ad) / max(ad_scale, 1.0))
            )
            u = max(-12.0, min(12.0, u))
            val = math.exp(u)
            exps[s.pid] = val
            denom += val
        for pid, val in exps.items():
            d = pool * (val / denom)
            per_sku[pid] += d
            per_seg_sku[g][pid] = d
            per_seg_total[g] += d
    return per_sku, per_seg_total, per_seg_sku


def generate(seed: int) -> DemandScenario:
    rng = random.Random(f"demand:{seed}")
    cat, names_pool = rng.choice(CATEGORIES)
    names = list(names_pool)
    rng.shuffle(names)

    base_price_lvl = _loguniform(rng, *PRICE_LEVEL)
    total_demand = _loguniform(rng, *DEMAND_LEVEL)
    s_conv = rng.uniform(*SEGMENT_SHARES[0])
    s_val = rng.uniform(*SEGMENT_SHARES[1])
    s_loy = max(0.12, 1.0 - s_conv - s_val)
    norm = s_conv + s_val + s_loy
    seg_base = tuple(total_demand * x / norm for x in (s_conv, s_val, s_loy))
    seg_trend = tuple(rng.uniform(*SEGMENT_TREND) for _ in SEGMENTS)
    seg_elast = tuple(rng.uniform(*SEG_ELASTICITY[name]) for name in SEGMENTS)
    seg_outside = tuple(rng.uniform(*OUTSIDE_OPTION) for _ in SEGMENTS)

    fest_period = rng.choice(FESTIVAL_PERIODS)
    fest_true = rng.uniform(*FESTIVAL_UPLIFT)
    fest_signal = round(fest_true * _mean_one(rng, LAST_YEAR_SIGMA), 2)

    # First draw raw SKU attributes so we can compute baseline forecasts for active SKUs
    raw_skus = []
    for i in range(N_ACTIVE + N_GAPS):
        is_gap = i >= N_ACTIVE
        pid = f"D{i + 1}" if not is_gap else f"G{i - N_ACTIVE + 1}"
        bp = _round_price(base_price_lvl * math.exp(rng.uniform(-PRICE_BAND, PRICE_BAND)))
        cost = _round_price(bp * rng.uniform(*COST_RATIO))
        min_p = _round_price(max(cost * 1.02, bp * MIN_PRICE_MULT))
        max_p = _round_price(bp * MAX_PRICE_MULT)
        aff_raw = [rng.uniform(0.4, 1.7) for _ in SEGMENTS]
        aff_mean = sum(aff_raw) / N_SEGMENTS
        seg_aff = tuple(x / aff_mean for x in aff_raw)
        elast_mult = rng.uniform(0.70, 1.35)
        promo_lift = rng.uniform(*PROMO_LIFT)
        alpha_down = rng.uniform(*REF_ALPHA_DOWN)
        alpha_up = rng.uniform(*REF_ALPHA_UP)
        fatigue_sens = rng.uniform(*FATIGUE_SENS)
        ad_gain = rng.uniform(*AD_GAIN)
        search_ratio = math.exp(rng.gauss(0.0, 0.14))

        if not is_gap:
            gap_type = "active"
            appeal = rng.uniform(*SKU_APPEAL)
            trend = rng.uniform(*SKU_TREND)
            blip_period = 0
            blip_mult = 1.0
        else:
            u = rng.random()
            acc = 0.0
            gap_type = GAP_TYPES[-1][0]
            for name, prob in GAP_TYPES:
                acc += prob
                if u <= acc:
                    gap_type = name
                    break
            appeal = rng.uniform(*GAP_APPEAL[gap_type])
            trend = rng.uniform(*GAP_TREND[gap_type])
            if gap_type == "blip":
                # Peak in t = -1 or 0 so naive max-spike detectors fall for it
                blip_period = rng.choice([-1, 0])
                blip_mult = rng.uniform(*BLIP_MULT)
            else:
                blip_period = 0
                blip_mult = 1.0

        raw_skus.append(DemandSku(
            pid=pid, name=names[i], is_gap=is_gap,
            unit_cost=cost, base_price=bp, min_price=min_p, max_price=max_p,
            house_forecast=100, order_cap=500, onboarding_fee=0.0,
            gap_type=gap_type, base_appeal=appeal, trend=trend, seg_affinity=seg_aff,
            price_elasticity=elast_mult, promo_lift=promo_lift,
            ref_alpha_down=alpha_down, ref_alpha_up=alpha_up,
            fatigue_sens=fatigue_sens, ad_gain=ad_gain,
            search_ratio=search_ratio, blip_period=blip_period, blip_mult=blip_mult,
        ))

    # Guarantee at least one rising_hit and one blip in every scenario so gap hunting always matters
    gap_types = [s.gap_type for s in raw_skus[N_ACTIVE:]]
    if "rising_hit" not in gap_types:
        idx = N_ACTIVE
        s0 = raw_skus[idx]
        raw_skus[idx] = replace(
            s0, gap_type="rising_hit",
            base_appeal=rng.uniform(*GAP_APPEAL["rising_hit"]),
            trend=rng.uniform(*GAP_TREND["rising_hit"]),
            blip_period=0, blip_mult=1.0,
        )
    if "blip" not in [s.gap_type for s in raw_skus[N_ACTIVE:]]:
        idx = next(
            (i for i in range(N_ACTIVE, N_ACTIVE + N_GAPS) if raw_skus[i].gap_type != "rising_hit"),
            N_ACTIVE + N_GAPS - 1,
        )
        s0 = raw_skus[idx]
        raw_skus[idx] = replace(
            s0, gap_type="blip",
            base_appeal=rng.uniform(*GAP_APPEAL["blip"]),
            trend=rng.uniform(*GAP_TREND["blip"]),
            blip_period=rng.choice([-1, 0]),
            blip_mult=rng.uniform(*BLIP_MULT),
        )

    active_ids = {s.pid for s in raw_skus if not s.is_gap}
    base_prices = {s.pid: s.base_price for s in raw_skus}
    zero_map = {s.pid: 0.0 for s in raw_skus}
    base_d, _, _ = _expected_intent_by_seg(
        raw_skus, active_ids, seg_base, seg_trend, seg_elast, seg_outside,
        t=1, prices=base_prices, ref_prices=base_prices, promos=zero_map,
        ad_spends=zero_map, ad_scale=100.0, cohorts=(1.0, 1.0, 1.0),
    )

    gross_rev = sum(base_d[s.pid] * s.base_price for s in raw_skus if not s.is_gap)
    ad_budget = round(gross_rev * AD_BUDGET_SHARE, 0)
    ad_scale = max(10.0, round(ad_budget * AD_SCALE_FRAC, 1))
    avg_margin = sum(base_d[s.pid] * (s.base_price - s.unit_cost) for s in raw_skus if not s.is_gap) / max(1, N_ACTIVE)

    skus = []
    for s in raw_skus:
        if not s.is_gap:
            true_base = max(20.0, base_d[s.pid])
            fc = max(15, int(round(true_base * _mean_one(rng, FORECAST_SIGMA))))
            cap = max(fc * 2, int(round(fc * ORDER_CAP_MULT)))
            fee = 0.0
        else:
            # Rough house estimate for unlisted gaps (intentionally noisy/uninformative)
            alone, _, _ = _expected_intent_by_seg(
                raw_skus, active_ids | {s.pid}, seg_base, seg_trend, seg_elast, seg_outside,
                t=1, prices=base_prices, ref_prices=base_prices, promos=zero_map,
                ad_spends=zero_map, ad_scale=ad_scale, cohorts=(1.0, 1.0, 1.0),
            )
            fc = max(15, int(round(max(20.0, alone[s.pid]) * _mean_one(rng, 0.35))))
            cap = max(fc * 3, int(round(max(alone[s.pid], 80.0) * ORDER_CAP_MULT)))
            fee = round(avg_margin * rng.uniform(*ONBOARD_FEE_MULT), 0)
        skus.append(replace(s, house_forecast=fc, order_cap=cap, onboarding_fee=fee))
    skus_t = tuple(skus)

    # Pre-draw noises
    demand_noise = {}
    search_noise = {}
    for s in skus_t:
        for t in range(1, PERIODS + 1):
            demand_noise[(s.pid, t)] = _mean_one(rng, DEMAND_SIGMA)
        for t in range(-PRESEASON + 1, PERIODS + 1):
            search_noise[(s.pid, t)] = _mean_one(rng, SEARCH_SIGMA)

    # Generate public pre-season telemetry & sales (t = -PRESEASON+1 .. 0)
    preseason_telemetry = []
    preseason_sales = {s.pid: [] for s in skus_t if not s.is_gap}
    for t in range(-PRESEASON + 1, 1):
        d_map, _, _ = _expected_intent_by_seg(
            skus_t, active_ids, seg_base, seg_trend, seg_elast, seg_outside,
            t=t, prices=base_prices, ref_prices=base_prices, promos=zero_map,
            ad_spends=zero_map, ad_scale=ad_scale, cohorts=(1.0, 1.0, 1.0),
        )
        fulfilled = {}
        oos = {}
        bounce = {}
        gap_searches = {}
        for s in skus_t:
            sn = search_noise[(s.pid, t)]
            if not s.is_gap:
                sold = max(0, int(round(d_map[s.pid] * _mean_one(rng, DEMAND_SIGMA * 0.6))))
                preseason_sales[s.pid].append(sold)
                base_s = d_map[s.pid] * SEARCH_PER_UNIT * s.search_ratio * sn
                fulfilled[s.pid] = max(0, int(round(base_s)))
                oos[s.pid] = 0
                bounce[s.pid] = max(0, int(round(base_s * 0.05)))
            else:
                # Gap search intent rises for rising_hit, stays flat for niche_ok, spikes once for blip
                step = t - (-PRESEASON + 1)
                raw_intent = total_demand * 0.14 * s.appeal_at(t) / (1.0 + s.appeal_at(t))
                if s.gap_type == "rising_hit":
                    raw_intent *= (1.0 + 0.18 * step)
                elif s.gap_type == "blip" and t == s.blip_period:
                    raw_intent *= s.blip_mult
                gap_searches[s.pid] = max(0, int(round(raw_intent * SEARCH_PER_UNIT * s.search_ratio * sn)))
        preseason_telemetry.append({
            "t": t,
            "fulfilled_searches": fulfilled,
            "oos_searches": oos,
            "price_bounce_searches": bounce,
            "assortment_gap_searches": gap_searches,
        })

    return DemandScenario(
        seed=seed,
        category=cat,
        skus=skus_t,
        seg_base=seg_base,
        seg_trend=seg_trend,
        seg_elast=seg_elast,
        seg_outside=seg_outside,
        festival_period=fest_period,
        festival_uplift_true=fest_true,
        last_year_uplift_signal=fest_signal,
        ad_budget=ad_budget,
        ad_scale=ad_scale,
        demand_noise=demand_noise,
        search_noise=search_noise,
        preseason_telemetry=tuple(preseason_telemetry),
        preseason_sales={k: tuple(v) for k, v in preseason_sales.items()},
    )
