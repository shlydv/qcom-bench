"""Warehouse scenario: dark stores, dual-zone capacity, perishable SKUs, weather surges.

Every number comes from random.Random(f"warehouse:{seed}"): same seed, same scenario.
Public vs hidden attributes are strictly separated via `public()` and `hidden()`.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

# ---------------------------------------------------------------- shape of the game
CYCLES = 8                      # 2-day operating cycles (16 days total)
PRESEASON = 4                   # historical cycles shown before cycle 1
N_STORES = 3                    # CBD, Residential, Tech-Park
N_SKUS = 8                      # 4 ambient + 4 cold
CONGESTION_THRESHOLD = 0.85     # utilization above which pick-pack congestion SLA penalties fire
OVERFLOW_PENALTY_PER_M3 = 120.0 # emergency overflow fee per m3 above 1.0x capacity
MAX_MARKDOWN = 0.50             # max clearance discount off retail price
MARKDOWN_LIFT_SLOPE = 2.6       # demand multiplier = 1 + slope * markdown_pct

# ---------------------------------------------------------------- stores
STORE_TEMPLATES = (
    ("DS1", "CBD Compact", (0.85, 1.05), (0.80, 0.95), (0.18, 0.28)),      # tighter space, higher SLA penalty
    ("DS2", "Residential Hub", (1.20, 1.45), (1.15, 1.35), (0.12, 0.20)),  # larger space
    ("DS3", "Tech-Park Express", (0.95, 1.15), (0.95, 1.10), (0.15, 0.25)),
)

# ---------------------------------------------------------------- SKUs
AMBIENT_NAMES = ("Basmati Rice 1kg", "Potato Chips Pack", "Cooking Oil 1L", "Instant Noodles 4p",
                 "Dry Pasta 500g", "Sparkling Soda 6p", "Oat Biscuits", "Green Tea Box")
COLD_NAMES = ("Fresh Milk 1L", "Greek Yogurt 400g", "Paneer Block 200g", "Cold-Pressed Juice",
              "Farm Eggs 12p", "Chicken Breast 500g", "Cut Salad Bowl", "Berry Smoothie")

DEMAND_SIGMA = 0.12             # realised demand lognormal sigma
WEATHER_BIAS_RANGE = (0.72, 1.38)  # hidden systematic bias of public weather forecast multiplier
WEATHER_NOISE_SIGMA = 0.12


def _mean_one(rng: random.Random, sigma: float) -> float:
    return math.exp(rng.gauss(0.0, sigma) - 0.5 * sigma * sigma)


@dataclass(frozen=True)
class StoreSpec:
    store_id: str
    name: str
    ambient_cap_m3: float
    cold_cap_m3: float
    congestion_penalty_rate: float    # $ per m3 equivalent at full quadratic breach
    stockout_sla_penalty: float       # $ per lost unit
    spill_frac: dict                  # dst_store_id -> fraction of unmet demand spilling
    rider_extra_cost: dict            # dst_store_id -> extra $ per spilled unit

    def public(self) -> dict:
        return {
            "store_id": self.store_id,
            "name": self.name,
            "ambient_cap_m3": self.ambient_cap_m3,
            "cold_cap_m3": self.cold_cap_m3,
            "congestion_threshold": CONGESTION_THRESHOLD,
            "congestion_penalty_rate": self.congestion_penalty_rate,
            "stockout_sla_penalty": self.stockout_sla_penalty,
            "spill_frac": dict(self.spill_frac),
            "rider_extra_cost": dict(self.rider_extra_cost),
        }


@dataclass(frozen=True)
class WarehouseSku:
    sku_id: str
    name: str
    zone: str                         # "ambient" | "cold"
    cube_m3: float
    shelf_life: int                   # cycles before expiry
    lead_time: int                    # cycles for MW order arrival (1 or 2)
    case_pack: int                    # MOQ increment
    wholesale_cost: float
    retail_price: float
    transfer_cost_per_unit: float
    disposal_cost_per_unit: float
    max_order_per_store: int

    def public(self) -> dict:
        return {
            "sku_id": self.sku_id,
            "name": self.name,
            "zone": self.zone,
            "cube_m3": self.cube_m3,
            "shelf_life": self.shelf_life,
            "lead_time": self.lead_time,
            "case_pack": self.case_pack,
            "wholesale_cost": self.wholesale_cost,
            "retail_price": self.retail_price,
            "transfer_cost_per_unit": self.transfer_cost_per_unit,
            "disposal_cost_per_unit": self.disposal_cost_per_unit,
            "max_order_per_store": self.max_order_per_store,
        }


@dataclass(frozen=True)
class WarehouseScenario:
    seed: int
    stores: tuple                     # tuple[StoreSpec, ...]
    skus: tuple                       # tuple[WarehouseSku, ...]
    # public
    weather_forecast: dict            # t (1..CYCLES) -> {"label": str, "ambient_mult": float, "cold_mult": float}
    opening_stock: dict               # (store_id, sku_id) -> tuple of (qty, age) lots
    preseason_sales: dict             # (store_id, sku_id) -> tuple of ints (length PRESEASON)
    # hidden
    base_demand: dict                 # (store_id, sku_id) -> float base demand per cycle
    demand_trend: dict                # (store_id, sku_id) -> float per-cycle trend
    weather_true_mult: dict           # t (1..CYCLES) -> {"ambient_mult": float, "cold_mult": float}
    forecast_bias_ambient: float
    forecast_bias_cold: float
    demand_noise: dict                # (store_id, sku_id, t) -> float mean-one multiplier

    @property
    def store_ids(self) -> tuple:
        return tuple(st.store_id for st in self.stores)

    @property
    def sku_ids(self) -> tuple:
        return tuple(sk.sku_id for sk in self.skus)

    def store(self, store_id: str) -> StoreSpec:
        for st in self.stores:
            if st.store_id == store_id:
                return st
        raise KeyError(f"unknown store {store_id!r}")

    def sku(self, sku_id: str) -> WarehouseSku:
        for sk in self.skus:
            if sk.sku_id == sku_id:
                return sk
        raise KeyError(f"unknown sku {sku_id!r}")

    def expected_demand(self, store_id: str, sku_id: str, t: int) -> float:
        sk = self.sku(sku_id)
        base = self.base_demand[(store_id, sku_id)]
        tr = self.demand_trend[(store_id, sku_id)]
        wm = self.weather_true_mult[t]["cold_mult" if sk.zone == "cold" else "ambient_mult"]
        return max(1.0, base * max(0.5, (1.0 + tr) ** (t - 1)) * wm)

    def public(self) -> dict:
        return {
            "seed": self.seed,
            "cycles": CYCLES,
            "preseason": PRESEASON,
            "congestion_threshold": CONGESTION_THRESHOLD,
            "overflow_penalty_per_m3": OVERFLOW_PENALTY_PER_M3,
            "max_markdown": MAX_MARKDOWN,
            "markdown_lift_slope": MARKDOWN_LIFT_SLOPE,
            "stores": [st.public() for st in self.stores],
            "skus": [sk.public() for sk in self.skus],
            "weather_forecast": {str(t): dict(v) for t, v in self.weather_forecast.items()},
            "opening_stock": {
                f"{sid}:{kid}": [[q, a] for q, a in lots]
                for (sid, kid), lots in self.opening_stock.items()
            },
            "preseason_sales": {
                f"{sid}:{kid}": list(vals)
                for (sid, kid), vals in self.preseason_sales.items()
            },
        }

    def hidden(self) -> dict:
        return {
            "base_demand": {f"{s}:{k}": round(v, 3) for (s, k), v in self.base_demand.items()},
            "demand_trend": {f"{s}:{k}": round(v, 4) for (s, k), v in self.demand_trend.items()},
            "weather_true_mult": {str(t): dict(v) for t, v in self.weather_true_mult.items()},
            "forecast_bias_ambient": round(self.forecast_bias_ambient, 4),
            "forecast_bias_cold": round(self.forecast_bias_cold, 4),
        }


def generate(seed: int) -> WarehouseScenario:
    rng = random.Random(f"warehouse:{seed}")
    amb_names = list(AMBIENT_NAMES)
    cold_names = list(COLD_NAMES)
    rng.shuffle(amb_names)
    rng.shuffle(cold_names)

    skus = []
    for i in range(N_SKUS):
        is_cold = i >= N_SKUS // 2
        zone = "cold" if is_cold else "ambient"
        name = cold_names[i - N_SKUS // 2] if is_cold else amb_names[i]
        sku_id = f"C{i - N_SKUS // 2 + 1}" if is_cold else f"A{i + 1}"
        cube = round(rng.uniform(0.010, 0.024) if is_cold else rng.uniform(0.012, 0.032), 4)
        shelf_life = rng.choice((2, 2, 3)) if is_cold else rng.choice((5, 6, 7))
        lead_time = rng.choice((1, 1, 2)) if is_cold else rng.choice((1, 2))
        case_pack = rng.choice((4, 6)) if is_cold else rng.choice((6, 10))
        retail = round(rng.uniform(4.5, 11.5) if is_cold else rng.uniform(3.5, 10.5), 2)
        cost = round(retail * rng.uniform(0.50, 0.66), 2)
        xfer_cost = round(retail * rng.uniform(0.06, 0.11), 2)
        disp_cost = round(cost * (0.18 if is_cold else 0.08), 2)
        skus.append(WarehouseSku(
            sku_id=sku_id, name=name, zone=zone, cube_m3=cube,
            shelf_life=shelf_life, lead_time=lead_time, case_pack=case_pack,
            wholesale_cost=cost, retail_price=retail,
            transfer_cost_per_unit=xfer_cost, disposal_cost_per_unit=disp_cost,
            max_order_per_store=240,
        ))
    skus_t = tuple(skus)

    # Hidden store x SKU demand rates
    base_demand = {}
    demand_trend = {}
    store_ids = [t[0] for t in STORE_TEMPLATES]
    for st_idx, (sid, _, _, _, _) in enumerate(STORE_TEMPLATES):
        scale = (0.95, 1.25, 1.05)[st_idx]
        for sk in skus_t:
            raw = rng.uniform(22.0, 58.0) * scale
            # Slight store specialization so lateral transfers create real value
            if sid == "DS1" and sk.zone == "cold":
                raw *= rng.uniform(1.05, 1.35)
            elif sid == "DS3" and sk.zone == "ambient":
                raw *= rng.uniform(0.75, 1.15)
            base_demand[(sid, sk.sku_id)] = raw
            demand_trend[(sid, sk.sku_id)] = rng.uniform(-0.08, 0.12)

    # Size store capacities so typical ~1.3x cycle stock fits ~75-85% (tight enough that hoarding jams!)
    stores = []
    for st_idx, (sid, sname, amb_mult_r, cold_mult_r, sla_r) in enumerate(STORE_TEMPLATES):
        amb_cyc_m3 = sum(base_demand[(sid, sk.sku_id)] * sk.cube_m3 for sk in skus_t if sk.zone == "ambient")
        cold_cyc_m3 = sum(base_demand[(sid, sk.sku_id)] * sk.cube_m3 for sk in skus_t if sk.zone == "cold")
        amb_cap = round(amb_cyc_m3 * rng.uniform(1.30, 1.65), 2)
        cold_cap = round(cold_cyc_m3 * rng.uniform(1.18, 1.48), 2)
        cong_rate = round(rng.uniform(450.0, 850.0), 1)
        sla_pen = round(rng.uniform(1.6, 3.2) * (1.2 if sid == "DS1" else 1.0), 2)
        others = [x for x in store_ids if x != sid]
        spill_frac = {o: round(rng.uniform(0.20, 0.30), 2) for o in others}
        rider_cost = {o: round(rng.uniform(0.65, 1.35), 2) for o in others}
        stores.append(StoreSpec(
            store_id=sid, name=sname, ambient_cap_m3=amb_cap, cold_cap_m3=cold_cap,
            congestion_penalty_rate=cong_rate, stockout_sla_penalty=sla_pen,
            spill_frac=spill_frac, rider_extra_cost=rider_cost,
        ))
    stores_t = tuple(stores)

    # Weather / event forecasts with hidden systematic bias
    bias_amb = rng.uniform(*WEATHER_BIAS_RANGE)
    bias_cold = rng.uniform(*WEATHER_BIAS_RANGE)
    weather_fc = {}
    weather_true = {}
    event_labels = ("normal", "heatwave", "rainstorm", "weekend_peak")
    for t in range(1, CYCLES + 1):
        ev = rng.choices(event_labels, weights=[0.45, 0.20, 0.15, 0.20])[0]
        if ev == "normal":
            a_t, c_t = rng.uniform(0.92, 1.08), rng.uniform(0.92, 1.08)
        elif ev == "heatwave":
            a_t, c_t = rng.uniform(0.95, 1.12), rng.uniform(1.32, 1.62)
        elif ev == "rainstorm":
            a_t, c_t = rng.uniform(1.28, 1.55), rng.uniform(1.10, 1.30)
        else:
            a_t, c_t = rng.uniform(1.22, 1.45), rng.uniform(1.22, 1.45)
        weather_true[t] = {"ambient_mult": round(a_t, 3), "cold_mult": round(c_t, 3)}
        # Public forecast is biased + noisy
        a_fc = max(0.70, a_t * bias_amb * _mean_one(rng, WEATHER_NOISE_SIGMA))
        c_fc = max(0.70, c_t * bias_cold * _mean_one(rng, WEATHER_NOISE_SIGMA))
        weather_fc[t] = {"label": ev, "ambient_mult": round(a_fc, 3), "cold_mult": round(c_fc, 3)}

    # Opening stock (~0.95x base demand, some slightly aged cold stock so FEFO matters immediately)
    opening_stock = {}
    preseason_sales = {}
    for st in stores_t:
        for sk in skus_t:
            bd = base_demand[(st.store_id, sk.sku_id)]
            qty = max(sk.case_pack, int(round(bd * rng.uniform(0.75, 1.10))))
            # Split into fresh (age 0) and optionally slightly aged (age 1) for cold
            if sk.zone == "cold" and sk.shelf_life >= 2 and rng.random() < 0.60:
                aged = int(round(qty * rng.uniform(0.25, 0.45)))
                opening_stock[(st.store_id, sk.sku_id)] = ((aged, 1), (qty - aged, 0))
            else:
                opening_stock[(st.store_id, sk.sku_id)] = ((qty, 0),)
            hist = [max(1, int(round(bd * _mean_one(rng, DEMAND_SIGMA)))) for _ in range(PRESEASON)]
            preseason_sales[(st.store_id, sk.sku_id)] = tuple(hist)

    demand_noise = {}
    for st in stores_t:
        for sk in skus_t:
            for t in range(1, CYCLES + 1):
                demand_noise[(st.store_id, sk.sku_id, t)] = _mean_one(rng, DEMAND_SIGMA)

    return WarehouseScenario(
        seed=seed,
        stores=stores_t,
        skus=skus_t,
        weather_forecast=weather_fc,
        opening_stock=opening_stock,
        preseason_sales=preseason_sales,
        base_demand=base_demand,
        demand_trend=demand_trend,
        weather_true_mult=weather_true,
        forecast_bias_ambient=bias_amb,
        forecast_bias_cold=bias_cold,
        demand_noise=demand_noise,
    )
