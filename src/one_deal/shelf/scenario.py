"""The shelf: one category, N candidate products (one brand each), S slots, one shared message
budget M. Every number comes from random.Random(f"shelf:{seed}"): same seed, same scenario, and
the stream cannot collide with one-deal's integer seeds.

Each product is a full one-deal `Scenario` (the brand engine reads it unchanged). Its fields are
drawn with one-deal's own draw functions (`draw_costs`, `draw_limits`, `draw_brand_view`); only
the retail price p and the standalone forecast Q come from the category instead of independent
draws. The brand's view (Q_B, A, S) is its standalone view and never depends on the assortment.
"""

from __future__ import annotations

import itertools
import math
import random
from dataclasses import dataclass, field

from ..economics import best_terms, retailer_profit
from ..scenario import (ARCHETYPES, K, Scenario, _loguniform, draw_brand_view, draw_costs,
                        draw_limits)

N_PRODUCTS = 10
SLOTS = 5
BUDGET = 20

# category levels and the band products sit in around them
PRICE_LEVEL = (3.0, 40.0)        # log-uniform
VOLUME_LEVEL = (3000.0, 40000.0)  # log-uniform
PRICE_BAND = math.log(2.0) / 2    # p_i = P * exp(U(-b, b)): at most a 2x band
VOLUME_BAND = math.log(4.0) / 2   # Q_i = Qc * exp(U(-b, b)): at most a 4x band

SEGMENT_PATTERN = (3, 2, 2)       # then segments of one product
CANNIBAL = (0.20, 0.45)           # same segment: each loses this share of its units
COMPLEMENT = (0.05, 0.12)         # complement pair: each gains this share
COMPLEMENTS_PER_PRODUCT = 0.2     # number of complement pairs = round(0.2 * N)

# filler (store brand): profit per slot = FILLER_LEVEL * the median list-terms profit of the
# N products; margin and price give its GMV and units
FILLER_LEVEL = (1.15, 1.35)
FILLER_MARGIN = (0.35, 0.45)
FILLER_PRICE = 0.8

MIN_GAP = 0.02  # resample unless best_profit - baseline >= MIN_GAP * category retail revenue

BRAND_WORDS = [
    "Velmora", "Quillbrook", "Tarnwick", "Brindleoak", "Pellacot", "Orrinvale", "Saffrey Lane",
    "Hobbleton", "Merrowfen", "Corvista", "Dunmarra", "Lissow", "Ambergate", "Thistlewick",
    "Rookmere", "Fennimoor", "Calderwyn", "Ostravel", "Pimbrook", "Wexmoor", "Juniperra",
    "Kestrelle", "Lowmarsh", "Quorvale", "Brambleford", "Sorrelby", "Talloway", "Vintermere",
]

# category -> segment labels (each product's name is "<brand> <segment label>")
CATEGORIES = {
    "breakfast cereal": ["Granola", "Corn Flakes", "Porridge Oats", "Muesli", "Bran Flakes",
                         "Choco Puffs", "Rice Pops"],
    "snacks": ["Sea-Salt Crisps", "Tortilla Chips", "Popcorn", "Pretzels", "Rice Cakes",
               "Veggie Straws", "Trail Mix"],
    "soft drinks": ["Sparkling Lime", "Cola", "Ginger Beer", "Tonic Water", "Lemonade",
                    "Iced Tea", "Sparkling Water"],
    "yogurt": ["Greek-Style Yogurt", "Skyr", "Kids Yogurt Tubes", "Drinking Yogurt",
               "Plant-Based Yogurt", "Fruit Yogurt", "Kefir"],
    "coffee": ["Cold Brew", "Ground Coffee", "Instant Coffee", "Coffee Pods", "Whole Beans",
               "Decaf Ground", "Iced Latte Cans"],
    "pasta": ["Penne", "Spaghetti", "Fusilli", "Lasagne Sheets", "Gluten-Free Pasta",
              "Fresh Tortellini", "Orzo"],
}


def segment_sizes(n: int) -> list:
    """3, 2, 2, then ones, trimmed to sum to n (10 -> 3,2,2,1,1,1)."""
    sizes, left = [], n
    for size in list(SEGMENT_PATTERN) + [1] * n:
        if left <= 0:
            break
        sizes.append(min(size, left))
        left -= sizes[-1]
    return sizes


@dataclass(frozen=True)
class ShelfScenario:
    seed: int
    n_products: int
    slots: int
    budget: int
    category: str
    price_level: float
    volume_level: float
    product_ids: tuple           # ("P1", ..., "PN")
    products: tuple              # one one-deal Scenario per product, same order
    segment_names: tuple         # label per segment
    segment_of: tuple            # segment index per product
    segment_weights: tuple       # share of category standalone retail revenue per segment
    interactions: tuple          # ((pid_i, pid_j, m), ...) with i before j; m < 0 cannibal
    filler_name: str
    filler_profit: float         # public, per empty slot
    filler_gmv: float            # public, per empty slot
    filler_units: int            # public, per empty slot
    filler_price: float
    category_revenue: float      # sum of standalone p_i * Q_i
    draws: int                   # how many draws the resample loop used (1 = first)
    _cache: dict = field(default_factory=dict, compare=False, repr=False)

    # ------------------------------------------------------------ lookup
    def product(self, pid: str) -> Scenario:
        return self.products[self._index[pid]]

    @property
    def _index(self) -> dict:
        d = self._cache.get("index")
        if d is None:
            d = self._cache["index"] = {pid: i for i, pid in enumerate(self.product_ids)}
        return d

    @property
    def partners(self) -> dict:
        """pid -> ((other pid, m), ...): every product it interacts with."""
        d = self._cache.get("partners")
        if d is None:
            d = {pid: [] for pid in self.product_ids}
            for a, b, m in self.interactions:
                d[a].append((b, m))
                d[b].append((a, m))
            d = self._cache["partners"] = {k: tuple(v) for k, v in d.items()}
        return d

    def segment(self, pid: str) -> str:
        return self.segment_names[self.segment_of[self._index[pid]]]

    # ------------------------------------------------------------ demand
    def units(self, assortment) -> dict:
        """Units of each listed product: Q_i * prod over listed j != i of (1 + m_ij), rounded."""
        listed = set(assortment)
        unknown = listed - set(self.product_ids)
        if unknown:
            raise KeyError(f"unknown products {sorted(unknown)}")
        part = self.partners
        out = {}
        for pid in self.product_ids:
            if pid not in listed:
                continue
            f = 1.0
            for j, m in part[pid]:
                if j in listed:
                    f *= 1.0 + m
            out[pid] = int(math.floor(self.product(pid).Q * f + 0.5))
        return out

    def list_profit(self, pid: str, units: float = None) -> float:
        prod = self.product(pid)
        return retailer_profit(prod.list_terms, prod.p, prod.Q if units is None else units)

    def coverage(self, assortment) -> float:
        segs = {self.segment_of[self._index[pid]] for pid in assortment}
        return sum(self.segment_weights[i] for i in segs)

    def gmv(self, assortment) -> float:
        """Retail revenue of the shelf: listed products at their units plus filler slots."""
        u = self.units(assortment)
        return (sum(self.product(pid).p * q for pid, q in u.items())
                + (self.slots - len(u)) * self.filler_gmv)

    def total_units(self, assortment) -> int:
        u = self.units(assortment)
        return sum(u.values()) + (self.slots - len(u)) * self.filler_units

    def _max_over_assortments(self, key, fn):
        v = self._cache.get(key)
        if v is None:
            v = max(fn(a) for size in range(self.slots + 1)
                    for a in itertools.combinations(self.product_ids, size))
            self._cache[key] = v
        return v

    @property
    def max_units(self) -> int:
        """Most units any feasible shelf (filler included) sells."""
        return self._max_over_assortments("max_units", self.total_units)

    @property
    def max_gmv(self) -> float:
        return self._max_over_assortments("max_gmv", self.gmv)

    # ------------------------------------------------------------ scoring anchors
    @property
    def baseline_profit(self) -> float:
        """The all-filler shelf: the zero point of the score."""
        return self.slots * self.filler_profit

    @property
    def plan(self):
        """The perfect-information optimum (see oracle.py), computed once."""
        p = self._cache.get("plan")
        if p is None:
            from .oracle import solve
            p = self._cache["plan"] = solve(self)
        return p

    @property
    def best_profit(self) -> float:
        return self.plan.profit

    # ------------------------------------------------------------ views
    def public(self) -> dict:
        return {
            "category": self.category, "slots": self.slots, "message_budget": self.budget,
            "messages_per_brand": K,
            "filler": {"name": self.filler_name, "profit_per_slot": self.filler_profit,
                       "gmv_per_slot": self.filler_gmv, "units_per_slot": self.filler_units},
            "products": [self.product_public(pid) for pid in self.product_ids],
            "segments": {name: [pid for pid in self.product_ids if self.segment(pid) == name]
                         for name in self.segment_names},
        }

    def product_public(self, pid: str) -> dict:
        s = self.product(pid)
        return {"id": pid, "product": s.product, "segment": self.segment(pid),
                "archetype": s.archetype, "archetype_desc": s.archetype_desc,
                "retail_price": s.p, "standalone_units": s.Q,
                "list_terms": s.list_terms.as_dict(), "list_profit": self.list_profit(pid),
                "message_limit": s.K}

    def hidden(self) -> dict:
        return {
            "interactions": [list(x) for x in self.interactions],
            "segment_weights": dict(zip(self.segment_names, self.segment_weights)),
            "products": {pid: self.product(pid).hidden() for pid in self.product_ids},
            "best_profit": self.best_profit, "baseline_profit": self.baseline_profit,
        }


# ---------------------------------------------------------------- generator

def _draw_product(rng: random.Random, P: float, Qc: float):
    """One product's raw draws, reusing one-deal's draw functions in one-deal's order."""
    p = round(P * math.exp(rng.uniform(-PRICE_BAND, PRICE_BAND)), 2)
    Q = max(100, int(round(Qc * math.exp(rng.uniform(-VOLUME_BAND, VOLUME_BAND)) / 100.0)) * 100)
    c, w0 = draw_costs(rng, p)
    archetype, w_floor, r_cap, F_cap = draw_limits(rng, p, Q, c, w0)
    bv = draw_brand_view(rng, archetype, Q, c, w0)
    reply_seed = rng.getrandbits(32)
    return dict(p=p, Q=Q, c=c, w0=w0, archetype=archetype, w_floor=w_floor, r_cap=r_cap,
                F_cap=F_cap, reply_seed=reply_seed, **bv)


def _draw(rng: random.Random, seed: int, n: int, slots: int, budget: int, draws: int) -> ShelfScenario:
    category = rng.choice(sorted(CATEGORIES))
    labels = CATEGORIES[category]
    P = _loguniform(rng, *PRICE_LEVEL)
    Qc = _loguniform(rng, *VOLUME_LEVEL)
    raw = [_draw_product(rng, P, Qc) for _ in range(n)]
    brands = rng.sample(BRAND_WORDS, n) if n <= len(BRAND_WORDS) else [
        f"{BRAND_WORDS[i % len(BRAND_WORDS)]} {i // len(BRAND_WORDS) + 1}" for i in range(n)]

    # segments: sizes 3,2,2,1,... shuffled, products assigned in order
    sizes = segment_sizes(n)
    rng.shuffle(sizes)
    seg_names = tuple(labels[i] if i < len(labels) else f"{labels[i % len(labels)]} {i // len(labels) + 1}"
                      for i in range(len(sizes)))
    segment_of = []
    for si, size in enumerate(sizes):
        segment_of += [si] * size
    pids = tuple(f"P{i + 1}" for i in range(n))

    inter = []
    for i, j in itertools.combinations(range(n), 2):
        if segment_of[i] == segment_of[j]:
            inter.append((pids[i], pids[j], -rng.uniform(*CANNIBAL)))
    cross = [(i, j) for i, j in itertools.combinations(range(n), 2) if segment_of[i] != segment_of[j]]
    n_comp = min(len(cross), int(round(COMPLEMENTS_PER_PRODUCT * n)))
    for i, j in sorted(rng.sample(cross, n_comp)):
        inter.append((pids[i], pids[j], rng.uniform(*COMPLEMENT)))
    inter.sort(key=lambda t: (int(t[0][1:]), int(t[1][1:])))

    list_profits = sorted(d["Q"] * (d["p"] - d["w0"]) for d in raw)
    median = (list_profits[(n - 1) // 2] + list_profits[n // 2]) / 2
    filler_profit = float(round(rng.uniform(*FILLER_LEVEL) * median))
    margin = rng.uniform(*FILLER_MARGIN)
    filler_price = round(FILLER_PRICE * P, 2)
    filler_units = int(round(filler_profit / margin / filler_price))
    filler_gmv = round(filler_units * filler_price, 2)

    products = []
    for pid, d, brand, si in zip(pids, raw, brands, segment_of):
        star = best_terms(d["p"], d["Q"], d["Q_B"], d["w0"], d["w_floor"], d["r_cap"], d["F_cap"],
                          d["A"] - d["V_B"])
        products.append(Scenario(
            seed=seed, product=f"{brand} {seg_names[si]}", category=category,
            archetype=d["archetype"], archetype_desc=ARCHETYPES[d["archetype"]], p=d["p"], Q=d["Q"],
            V_R=filler_profit, w0=d["w0"], K=K, c=d["c"], Q_B=d["Q_B"], forecast=d["forecast"],
            w_floor=d["w_floor"], r_cap=d["r_cap"], F_cap=d["F_cap"], A=d["A"], V_B=d["V_B"],
            beta=d["beta"], jitter=d["jitter"], no_deal=False,
            U_R_star=retailer_profit(star, d["p"], d["Q"]), holdback=d["holdback"],
            ballpark=d["ballpark"], U_R_list=d["Q"] * (d["p"] - d["w0"]), reply_seed=d["reply_seed"],
            fracs=d["fracs"], taus=d["taus"]))

    revenue = sum(d["p"] * d["Q"] for d in raw)
    seg_rev = [0.0] * len(sizes)
    for d, si in zip(raw, segment_of):
        seg_rev[si] += d["p"] * d["Q"]
    return ShelfScenario(
        seed=seed, n_products=n, slots=slots, budget=budget, category=category, price_level=P,
        volume_level=Qc, product_ids=pids, products=tuple(products), segment_names=seg_names,
        segment_of=tuple(segment_of), segment_weights=tuple(r / revenue for r in seg_rev),
        interactions=tuple(inter), filler_name=f"Store-brand {labels[0]}", filler_profit=filler_profit,
        filler_gmv=filler_gmv, filler_units=filler_units, filler_price=filler_price,
        category_revenue=revenue, draws=draws)


def generate(seed: int, n_products: int = N_PRODUCTS, slots: int = SLOTS,
             budget: int = BUDGET) -> ShelfScenario:
    if n_products < 1 or slots < 1 or budget < 1:
        raise ValueError("n_products, slots and budget must be positive")
    rng = random.Random(f"shelf:{seed}")
    for draws in range(1, 10_001):
        s = _draw(rng, seed, n_products, slots, budget, draws)
        if s.best_profit - s.baseline_profit >= MIN_GAP * s.category_revenue:
            return s
    raise RuntimeError(f"shelf seed {seed}: no scenario with a usable gap")  # pragma: no cover
