"""Season scenario: the category, ten products (one brand each), the hidden demand truth, the
house forecast, the search data and every pre-drawn noise term.

Every number comes from random.Random(f"season:{seed}"): same seed, same scenario. All noise the
game will ever use (realised demand per product and period, search noise) is drawn here, so every
player faces the same noise whatever it does.

All numeric constants are provisional and live at the top of this module (README "Season
environment" lists them in one table).
"""

from __future__ import annotations

import copy
import math
import random
from dataclasses import dataclass, field, replace

from ..economics import round_F, round_r, round_w
from ..scenario import ARCHETYPES, _loguniform, draw_costs, draw_limits

# ---------------------------------------------------------------- shape of the game
PERIODS = 6                 # periods in the season (4 weeks each)
CYCLE = 2                   # periods per deal cycle
REVIEW_PERIODS = (1, 3, 5)  # a range review opens before each of these periods
SLOTS = 5
N_PRODUCTS = 10
N_LAUNCHES = 6              # new launches among the products; the rest are established
MESSAGE_POOL = 18           # messages for the whole season
K_REVIEW = 6                # at most this many messages per brand per review
PRESEASON = 6               # pre-season periods of search data (t = -5..0)

# ---------------------------------------------------------------- category and segments
PRICE_LEVEL = (3.0, 40.0)         # category price level P, log-uniform
PRICE_BAND = math.log(2.0) / 2    # p_i = P * exp(U(-b, b))
VOLUME_LEVEL = (1500.0, 15000.0)  # category segment-demand level per period, log-uniform
SEGMENT_BAND = math.log(3.0) / 2  # D_g base = level * exp(U(-b, b))
SEGMENT_SIZES = (3, 2, 2, 1, 1, 1)
SEGMENT_TREND = (-0.03, 0.03)     # per-period growth of segment demand
FESTIVAL_PERIODS = (2, 3, 4, 5, 6)  # the public festival period is drawn from these
FESTIVAL_SEG_PROB = 0.5           # each segment has a festival uplift with this probability
FESTIVAL_UPLIFT = (1.3, 2.0)      # one-period multiplier on D_g in the festival period
LAST_YEAR_SIGMA = 0.12            # last year's uplift signal = true uplift * lognormal(sigma)

# ---------------------------------------------------------------- products
ESTABLISHED_APPEAL = (0.4, 2.5)   # log-uniform
ESTABLISHED_TREND = (-0.02, 0.02)
ESTABLISHED_FORECAST_SIGMA = 0.05  # house mid = truth * lognormal(sigma)
ESTABLISHED_BAND = (0.90, 1.10)   # house low / high as multiples of mid
LAUNCH_APPEAL = (0.4, 2.0)        # launch prior appeal (the "ok" level), log-uniform
LAUNCH_TYPES = (("flop", 0.55), ("ok", 0.25), ("hit", 0.20))
LAUNCH_MULT = {"flop": (0.25, 0.55), "ok": (0.80, 1.25), "hit": (1.6, 2.6)}  # true appeal / prior
LAUNCH_TREND = {"flop": (-0.30, -0.08), "ok": (-0.05, 0.05), "hit": (0.15, 0.35)}
LAUNCH_SIGNAL_WEIGHT = 0.35       # house mid uses prior * exp(weight*log(mult) + N(0, sigma))
LAUNCH_SIGNAL_SIGMA = 0.25
LAUNCH_BAND = (0.45, 2.0)         # house low / high as multiples of mid
DEMAND_SIGMA = 0.12               # realised demand = mean * mean-one lognormal(sigma)

# ---------------------------------------------------------------- scenario regime (hidden)
# Three per-scenario draws, from their own random stream so no other number of a seed moves. They are
# what makes the best style of play depend on the scenario.
REGIME_MEMORY = (0.0, 2.0)          # memory_strength: scales goodwill moves and reopened renewals
REGIME_HIT_SHARE = (0.05, 0.45)     # share of launches that are hits (ok stays 0.25, flops take the rest)
REGIME_SIGNAL_SIGMA = (0.08, 0.60)  # sigma of a launch's hidden search/buy ratio: how noisy its signal is
SEARCH_TREND_NOISE = 0.25           # a launch's search series also drifts off its appeal trend by
                                    # N(0, SEARCH_TREND_NOISE x signal_sigma) per period, hidden

# ---------------------------------------------------------------- category history (public)
# "Last season in this category": launches and brand renewals drawn from this scenario's own regime
# (its own stream random.Random(f"season-history:{seed}"), so no other number of a seed moves).
N_HIST_LAUNCHES = 8
N_HIST_RENEWALS = 8                 # half pushed hard, half left a generous deal
HIST_PUSHED_SURPLUS = (0.10, 0.80)  # surplus share the old deal left a pushed brand (engine: <= GW_SQUEEZED = 0.35 cools)
HIST_GENEROUS_SURPLUS = (0.80, 1.00)  # ... a brand left a generous deal (engine: >= 0.90 warms)
# bin edges of the coarse outcome shown to the player
HIST_PUSHED_EDGES = (0.15, 0.75)    # share of the way back to list terms: < first "same terms", < second
                                    # "reopened part of the way", else "at or near list terms"
HIST_GENEROUS_EDGES = (0.05, 0.30)  # extra room multiplier (GW_ROOM x goodwill): < first "no more flexible",
                                    # < second "somewhat more room", else "much more room"
HIST_PUSHED_WORDS = ("renewed on the same terms", "reopened part of the way back to list terms",
                     "came back at or near list terms")
HIST_GENEROUS_WORDS = ("no more flexible than before", "somewhat more room", "much more room")

# ---------------------------------------------------------------- search data
SEARCH_PER_UNIT = 4.0             # public: searches per unit of standalone demand (on average)
SEARCH_SIGMA = 0.15
SEARCH_RATIO_SIGMA = {"established": 0.08, "launch": 0.30}  # hidden per-product search/buy ratio
BLIP_PROB = 0.3                   # a pre-season product series has one blip with this probability
BLIP = (1.6, 2.5)                 # the blip multiplies one pre-season period

# ---------------------------------------------------------------- stock and money
HOLDING_RATE = 0.015              # of the wholesale price paid, per unit carried into a period
LIQUIDATION = 0.35                # public: share of wholesale recovered on liquidated units
FEE_EARN_SHARE = 0.3             # the fee is earned pro rata to units ordered in the cycle, in full
                                  # at this share of the brand's cycle forecast at signing
ORDER_CAP_MULT = 3.0              # an order is at most this multiple of the house forecast high
FILLER_LEVEL = (0.55, 0.75)       # filler profit per slot-period = level * median list margin
FILLER_MARGIN = (0.35, 0.45)
FILLER_PRICE = 0.8

# ---------------------------------------------------------------- brands (hidden)
B_CAP = {("national", True): (0.40, 0.80), ("national", False): (0.10, 0.30),
         ("regional", True): (0.15, 0.40), ("regional", False): (0.05, 0.30),
         ("challenger", True): (0.00, 0.15), ("challenger", False): (0.00, 0.15)}
KAPPA = (0.05, 0.15)              # leftover share of its forecast the brand expects
WALKAWAY_SHARE = (0.50, 0.80)     # V_B = share * A (one-deal uses 0.35-0.75)
HOLDBACK = (0.10, 0.45)
BALLPARK = (1.5, 2.5)
EXPANSION_PROB = 0.3
# brand forecast odds (optimistic, pessimistic, near) and multiples of the house mid
BRAND_FORECAST = {
    False: ((0.35, 0.25, 0.40), (1.10, 1.40), (0.75, 0.95), (0.92, 1.08)),
    True: ((0.60, 0.10, 0.30), (1.25, 2.00), (0.60, 0.85), (0.90, 1.10)),
}

BRAND_WORDS = [
    "Velmora", "Quillbrook", "Tarnwick", "Brindleoak", "Pellacot", "Orrinvale", "Saffrey Lane",
    "Hobbleton", "Merrowfen", "Corvista", "Dunmarra", "Lissow", "Ambergate", "Thistlewick",
    "Rookmere", "Fennimoor", "Calderwyn", "Ostravel", "Pimbrook", "Wexmoor", "Juniperra",
    "Kestrelle", "Lowmarsh", "Quorvale", "Brambleford", "Sorrelby", "Talloway", "Vintermere",
]
CATEGORIES = {
    "breakfast cereal": ["Granola", "Corn Flakes", "Porridge Oats", "Muesli", "Bran Flakes", "Choco Puffs"],
    "snacks": ["Sea-Salt Crisps", "Tortilla Chips", "Popcorn", "Pretzels", "Rice Cakes", "Trail Mix"],
    "soft drinks": ["Sparkling Lime", "Cola", "Ginger Beer", "Tonic Water", "Lemonade", "Iced Tea"],
    "yogurt": ["Greek-Style Yogurt", "Skyr", "Kids Yogurt Tubes", "Drinking Yogurt", "Plant-Based Yogurt", "Kefir"],
    "coffee": ["Cold Brew", "Ground Coffee", "Instant Coffee", "Coffee Pods", "Whole Beans", "Iced Latte Cans"],
    "pasta": ["Penne", "Spaghetti", "Fusilli", "Lasagne Sheets", "Gluten-Free Pasta", "Orzo"],
}


def _mean_one(rng: random.Random, sigma: float) -> float:
    return math.exp(rng.gauss(0.0, sigma) - 0.5 * sigma * sigma)


def _round10(x: float) -> int:
    return max(10, int(round(x / 10.0)) * 10)


@dataclass(frozen=True)
class SeasonProduct:
    pid: str
    name: str
    segment: int
    launch: bool
    # public
    p: float
    w0: float
    house_low: int
    house_mid: int
    house_high: int
    F_max_public: float
    order_cap: int
    # hidden truth
    appeal: float              # a_i (appeal at t = 1)
    trend: float               # rho_i
    kind: str                  # established | flop | ok | hit
    search_ratio: float
    # hidden brand
    archetype: str
    c: float
    w_floor: float
    r_cap: float
    F_cap: float
    b_cap: float
    kappa: float
    walkaway_share: float
    beta: float
    jitter: tuple
    fracs: tuple
    holdback: float
    ballpark: float
    expansion_minded: bool
    brand_forecast: str        # optimistic | pessimistic | near
    qb0: float                 # brand's initial forecast of its units per period
    reply_seed: int

    def appeal_at(self, t: int) -> float:
        return self.appeal * (1.0 + self.trend) ** (t - 1)

    def frac(self, n: int) -> float:
        return 0.0 if n <= 0 else self.fracs[min(n, K_REVIEW) - 1]

    def public(self) -> dict:
        return {"id": self.pid, "product": self.name, "launch": self.launch,
                "brand_type": self.archetype, "brand_type_desc": ARCHETYPES[self.archetype],
                "status": "new launch" if self.launch else "established",
                "retail_price": self.p, "list_wholesale_price": self.w0,
                "house_forecast": {"low": self.house_low, "mid": self.house_mid, "high": self.house_high},
                "max_listing_fee": self.F_max_public, "max_order": self.order_cap}

    def hidden(self) -> dict:
        keys = ("appeal", "trend", "kind", "search_ratio", "c", "w_floor", "r_cap",
                "F_cap", "b_cap", "kappa", "walkaway_share", "beta", "fracs", "holdback", "ballpark",
                "expansion_minded", "brand_forecast", "qb0")
        return {k: getattr(self, k) for k in keys}


@dataclass(frozen=True)
class SeasonScenario:
    seed: int
    category: str
    price_level: float
    volume_level: float
    product_ids: tuple
    products: tuple
    segment_names: tuple
    seg_base: tuple             # D_g base (t = 1, no festival)
    seg_trend: tuple
    festival_period: int        # public
    festival_uplift: tuple      # true multiplier per segment (1.0 = none)
    last_year_uplift: tuple     # public noisy signal per segment
    memory_strength: float      # hidden regime: how much brands remember (scales goodwill and reopening)
    hit_share: float            # hidden regime: share of launches that are hits
    signal_sigma: float         # hidden regime: sigma of a launch's search/buy ratio
    demand_noise: tuple         # [i][t-1], t = 1..PERIODS, mean-one lognormal
    history: dict = field(compare=False, repr=False)  # public: last season's launches and renewals (a pure
                                # function of the seed, so left out of equality and the hash)
    search_product: tuple       # [i][j], j = 0..PRESEASON+PERIODS-1 (t = -5..6), counts
    search_segment: tuple       # [g][j]
    blips: tuple                # (pid, t) of each pre-season blip
    filler_name: str
    filler_profit: float
    filler_units: int
    filler_revenue: float
    _cache: dict = field(default_factory=dict, compare=False, repr=False)

    @property
    def _index(self) -> dict:
        d = self._cache.get("index")
        if d is None:
            d = self._cache["index"] = {pid: i for i, pid in enumerate(self.product_ids)}
        return d

    def product(self, pid: str) -> SeasonProduct:
        return self.products[self._index[pid]]

    def index(self, pid: str) -> int:
        return self._index[pid]

    def segment_of(self, pid: str) -> int:
        return self.product(pid).segment

    def segment_name(self, pid: str) -> str:
        return self.segment_names[self.product(pid).segment]

    # ------------------------------------------------------------ demand truth
    def D(self, g: int, t: int) -> float:
        """Segment demand D_g(t). The festival uplift applies only in the festival period."""
        d = self.seg_base[g] * (1.0 + self.seg_trend[g]) ** (t - 1)
        if t == self.festival_period:
            d *= self.festival_uplift[g]
        return d

    def mean_demand(self, listed, t: int) -> dict:
        """Attraction model with an outside option: D_g(t) * a_i(t) / (1 + sum of a_j(t) listed in g)."""
        key = ("mean", tuple(listed), t)
        hit = self._cache.get(key)
        if hit is not None:
            return dict(hit)
        listed = list(listed)
        idx = self._index
        tot = {}
        for pid in listed:
            pr = self.products[idx[pid]]
            tot[pr.segment] = tot.get(pr.segment, 0.0) + pr.appeal_at(t)
        out = {}
        for pid in listed:
            pr = self.products[idx[pid]]
            out[pid] = self.D(pr.segment, t) * pr.appeal_at(t) / (1.0 + tot[pr.segment])
        self._cache[key] = out
        return dict(out)

    def house_expected(self, listed) -> dict:
        """What the house forecast implies for each listed product in this assortment: the house
        mid is a standalone t = 1 mean, so it fixes a house appeal a_h = mid / (D_g(1) - mid); the
        attraction formula with house appeals then gives the expected units per period when the
        listed set is shared (no trend, no festival)."""
        listed = list(listed)
        ah, tot = {}, {}
        for pid in listed:
            pr = self.product(pid)
            base = self.seg_base[pr.segment]
            ah[pid] = pr.house_mid / max(base - pr.house_mid, 0.02 * base)
            tot[pr.segment] = tot.get(pr.segment, 0.0) + ah[pid]
        return {pid: self.seg_base[self.product(pid).segment] * ah[pid]
                / (1.0 + tot[self.product(pid).segment]) for pid in listed}

    def standalone_mean(self, pid: str, t: int) -> float:
        return self.mean_demand([pid], t)[pid]

    def realised_demand(self, listed, t: int) -> dict:
        """Mean demand times the pre-drawn noise, rounded to whole units."""
        m = self.mean_demand(listed, t)
        return {pid: int(math.floor(v * self.demand_noise[self.index(pid)][t - 1] + 0.5))
                for pid, v in m.items()}

    def total_segment_demand(self) -> float:
        """sum over segments and periods of D_g(t): the coverage denominator."""
        return sum(self.D(g, t) for g in range(len(self.segment_names)) for t in range(1, PERIODS + 1))

    # ------------------------------------------------------------ anchors
    @property
    def zero_point(self) -> float:
        """Profit of the all-filler season (do nothing)."""
        return PERIODS * SLOTS * self.filler_profit

    # ------------------------------------------------------------ views
    def public(self) -> dict:
        return {
            "category": self.category, "periods": PERIODS, "cycle_periods": CYCLE,
            "review_periods": list(REVIEW_PERIODS), "slots": SLOTS, "message_pool": MESSAGE_POOL,
            "messages_per_brand_per_review": K_REVIEW,
            "filler": {"name": self.filler_name, "profit_per_slot_period": self.filler_profit,
                       "units_per_slot_period": self.filler_units,
                       "retail_revenue_per_slot_period": self.filler_revenue},
            "products": [self.product_public(pid) for pid in self.product_ids],
            "segments": {name: [pid for pid in self.product_ids if self.segment_name(pid) == name]
                         for name in self.segment_names},
            "festival_period": self.festival_period,
            "last_year_festival_uplift": dict(zip(self.segment_names, self.last_year_uplift)),
            "holding_rate": HOLDING_RATE, "liquidation_rate": LIQUIDATION,
            "search_per_unit": SEARCH_PER_UNIT,
            "history": copy.deepcopy(self.history),
        }

    def product_public(self, pid: str) -> dict:
        d = self.product(pid).public()
        d["segment"] = self.segment_name(pid)
        return d

    def hidden(self) -> dict:
        return {
            "segment_base": dict(zip(self.segment_names, self.seg_base)),
            "segment_trend": dict(zip(self.segment_names, self.seg_trend)),
            "festival_uplift": dict(zip(self.segment_names, self.festival_uplift)),
            "blips": [list(b) for b in self.blips],
            "products": {pid: self.product(pid).hidden() for pid in self.product_ids},
            "standalone_mean": {pid: [round(self.standalone_mean(pid, t), 1) for t in range(1, PERIODS + 1)]
                                for pid in self.product_ids},
            "zero_point": self.zero_point,
            "regime": {"memory_strength": self.memory_strength, "hit_share": self.hit_share,
                       "signal_sigma": self.signal_sigma},
        }


# ---------------------------------------------------------------- generator

def redraw_noise(sc: SeasonScenario, key) -> SeasonScenario:
    """The same scenario (hidden appeals, trends, brands, search data) with the realised-demand noise
    drawn again from its own stream. Used to separate luck from skill."""
    rng = random.Random(f"season-noise:{sc.seed}:{key}")
    noise = tuple(tuple(_mean_one(rng, DEMAND_SIGMA) for _ in range(PERIODS)) for _ in sc.product_ids)
    return replace(sc, demand_noise=noise, _cache={})


def _thresholds(beta: float, jitter) -> tuple:
    fracs, run = [], 0.0
    for k in range(1, K_REVIEW):
        f = min(max((k / K_REVIEW) ** (1.0 / beta) + jitter[k - 1], 0.0), 1.0)
        run = max(run, f)
        fracs.append(run)
    fracs.append(1.0)
    return tuple(fracs)


def _floor05(x: float) -> float:
    return math.floor(x * 20 + 1e-7) / 20


def _history_launches(hrng, seg_names, seg_base, seg_trend, festival_uplift, festival_period, hit_share, signal_sigma):
    """Last season's launches, drawn like the current ones (same formulas and constants) with this
    scenario's hit_share and signal_sigma. Standalone, in a segment of this category."""
    kinds, weights = zip(*(("flop", 0.75 - hit_share), ("ok", 0.25), ("hit", hit_share)))
    ts = list(range(1 - PRESEASON, 1))
    out = []
    for _ in range(N_HIST_LAUNCHES):
        g = hrng.randrange(len(seg_base))
        prior = _loguniform(hrng, *LAUNCH_APPEAL)
        kind = hrng.choices(kinds, weights=weights)[0]
        mult = hrng.uniform(*LAUNCH_MULT[kind])
        appeal = prior * mult
        trend = hrng.uniform(*LAUNCH_TREND[kind])
        a_house = prior * math.exp(LAUNCH_SIGNAL_WEIGHT * math.log(mult) + hrng.gauss(0.0, LAUNCH_SIGNAL_SIGMA))
        mid = seg_base[g] * a_house / (1.0 + a_house)
        ratio = math.exp(hrng.gauss(0.0, signal_sigma))
        drift = hrng.gauss(0.0, SEARCH_TREND_NOISE * signal_sigma)

        def D(t):
            return seg_base[g] * (1.0 + seg_trend[g]) ** (t - 1)

        def a_at(t):
            return appeal * (1.0 + trend) ** (t - 1)

        blip_t = hrng.choice(ts) if hrng.random() < BLIP_PROB else None
        blip_m = hrng.uniform(*BLIP) if blip_t is not None else 1.0
        row = []
        for t in ts:
            a = a_at(t)
            v = SEARCH_PER_UNIT * ratio * D(t) * a / (1.0 + a) * _mean_one(hrng, SEARCH_SIGMA)
            v *= (1.0 + drift) ** (t - 1)
            if t == blip_t:
                v *= blip_m
            row.append(int(round(v)))
        sold = []
        for t in range(1, CYCLE + 1):
            a = a_at(t)
            sold.append(D(t) * a / (1.0 + a) * _mean_one(hrng, DEMAND_SIGMA))
        out.append({"segment": seg_names[g], "house_forecast": {"low": _round10(LAUNCH_BAND[0] * mid),
                                                     "mid": _round10(mid),
                                                     "high": _round10(LAUNCH_BAND[1] * mid)},
                    "pre_launch_searches": row,
                    "mean_units_per_period": int(round(sum(sold) / len(sold))),
                    "outcome": kind})
    return out


def _history_renewals(hrng, memory_strength):
    """Last season's brands: half the retailer pushed hard, half left a generous deal. Each record is
    produced with brand.py's own memory functions under this scenario's memory_strength; the player
    sees only a coarse outcome."""
    from .brand import GW_ROOM, GW_STEP, GW_SQUEEZED, GW_SURPLUS_GOOD, BrandMemory, reopen_share
    recs = []
    for pushed in [True] * (N_HIST_RENEWALS // 2) + [False] * (N_HIST_RENEWALS // 2):
        mem = BrandMemory(qb=1.0, strength=memory_strength)
        s = hrng.uniform(*(HIST_PUSHED_SURPLUS if pushed else HIST_GENEROUS_SURPLUS))
        if s <= GW_SQUEEZED:
            mem.bump(1, "squeezed", -GW_STEP)
        elif s >= GW_SURPLUS_GOOD:
            mem.bump(1, "generous", GW_STEP)
        if pushed:
            v = reopen_share(s, mem.G, memory_strength)       # share of the way back to list terms
            edges, words = HIST_PUSHED_EDGES, HIST_PUSHED_WORDS
        else:
            v = GW_ROOM * mem.G                               # extra room multiplier (1 + v)
            edges, words = HIST_GENEROUS_EDGES, HIST_GENEROUS_WORDS
        word = words[0] if v < edges[0] else words[1] if v < edges[1] else words[2]
        recs.append({"brand_type": hrng.choice(sorted(ARCHETYPES)),
                     "treatment": "pushed hard" if pushed else "left a generous deal", "outcome": word})
    hrng.shuffle(recs)
    return recs


def generate(seed: int) -> SeasonScenario:
    rng = random.Random(f"season:{seed}")
    rrng = random.Random(f"season-regime:{seed}")
    memory_strength = rrng.uniform(*REGIME_MEMORY)
    hit_share = rrng.uniform(*REGIME_HIT_SHARE)
    signal_sigma = rrng.uniform(*REGIME_SIGNAL_SIGMA)
    launch_types = (("flop", 0.75 - hit_share), ("ok", 0.25), ("hit", hit_share))
    search_drift = [rrng.gauss(0.0, SEARCH_TREND_NOISE * signal_sigma) for _ in range(N_PRODUCTS)]
    category = rng.choice(sorted(CATEGORIES))
    labels = CATEGORIES[category]
    P = _loguniform(rng, *PRICE_LEVEL)
    V = _loguniform(rng, *VOLUME_LEVEL)

    sizes = list(SEGMENT_SIZES)
    rng.shuffle(sizes)
    n_seg = len(sizes)
    seg_names = tuple(labels[:n_seg])
    seg_base = tuple(V * math.exp(rng.uniform(-SEGMENT_BAND, SEGMENT_BAND)) for _ in range(n_seg))
    seg_trend = tuple(rng.uniform(*SEGMENT_TREND) for _ in range(n_seg))
    festival_period = rng.choice(FESTIVAL_PERIODS)
    festival_uplift = tuple(rng.uniform(*FESTIVAL_UPLIFT) if rng.random() < FESTIVAL_SEG_PROB else 1.0
                            for _ in range(n_seg))
    last_year = tuple(round(u * math.exp(rng.gauss(0.0, LAST_YEAR_SIGMA)), 2) for u in festival_uplift)

    segment_of = []
    for g, size in enumerate(sizes):
        segment_of += [g] * size
    n = len(segment_of)
    launch_idx = set(rng.sample(range(n), N_LAUNCHES))
    brands = rng.sample(BRAND_WORDS, n)
    pids = tuple(f"P{i + 1}" for i in range(n))

    raw = []
    for i in range(n):
        g = segment_of[i]
        launch = i in launch_idx
        p = round(P * math.exp(rng.uniform(-PRICE_BAND, PRICE_BAND)), 2)
        c, w0 = draw_costs(rng, p)
        if launch:
            prior = _loguniform(rng, *LAUNCH_APPEAL)
            kinds, weights = zip(*launch_types)
            kind = rng.choices(kinds, weights=weights)[0]
            mult = rng.uniform(*LAUNCH_MULT[kind])
            appeal = prior * mult
            trend = rng.uniform(*LAUNCH_TREND[kind])
            a_house = prior * math.exp(LAUNCH_SIGNAL_WEIGHT * math.log(mult)
                                       + rng.gauss(0.0, LAUNCH_SIGNAL_SIGMA))
            mid = seg_base[g] * a_house / (1.0 + a_house)
            band = LAUNCH_BAND
        else:
            kind = "established"
            appeal = _loguniform(rng, *ESTABLISHED_APPEAL)
            trend = rng.uniform(*ESTABLISHED_TREND)
            mid = seg_base[g] * appeal / (1.0 + appeal) * math.exp(rng.gauss(0.0, ESTABLISHED_FORECAST_SIGMA))
            band = ESTABLISHED_BAND
        house_mid = _round10(mid)
        house_low, house_high = _round10(band[0] * mid), _round10(band[1] * mid)
        ratio = math.exp(rng.gauss(0.0, signal_sigma if launch else SEARCH_RATIO_SIGMA["established"]))

        archetype, w_floor, r_cap, F_cap = draw_limits(rng, p, CYCLE * house_mid, c, w0)
        b_cap = _floor05(rng.uniform(*B_CAP[(archetype, launch)]))
        kappa = rng.uniform(*KAPPA)
        walkaway = rng.uniform(*WALKAWAY_SHARE)
        beta = _loguniform(rng, 0.4, 2.5)
        jitter = tuple(rng.uniform(-0.03, 0.03) for _ in range(K_REVIEW - 1))
        holdback = rng.uniform(*HOLDBACK)
        ballpark = rng.uniform(*BALLPARK)
        expansion = rng.random() < EXPANSION_PROB
        odds, opt, pess, near = BRAND_FORECAST[launch]
        bf = rng.choices(["optimistic", "pessimistic", "near"], weights=odds)[0]
        m = rng.uniform(*{"optimistic": opt, "pessimistic": pess, "near": near}[bf])
        qb0 = float(_round10(m * house_mid))
        raw.append(dict(
            pid=pids[i], name=f"{brands[i]} {seg_names[g]}", segment=g, launch=launch, p=p, w0=w0,
            house_low=house_low, house_mid=house_mid, house_high=house_high,
            F_max_public=float(math.floor(0.5 * CYCLE * house_high * p)),
            order_cap=int(math.ceil(ORDER_CAP_MULT * house_high)),
            appeal=appeal, trend=trend, kind=kind, search_ratio=ratio, archetype=archetype, c=c,
            w_floor=round_w(w_floor), r_cap=round_r(r_cap), F_cap=round_F(F_cap), b_cap=b_cap,
            kappa=kappa, walkaway_share=walkaway, beta=beta, jitter=jitter,
            fracs=_thresholds(beta, jitter), holdback=holdback, ballpark=ballpark,
            expansion_minded=expansion, brand_forecast=bf, qb0=qb0, reply_seed=rng.getrandbits(32)))
    products = tuple(SeasonProduct(**d) for d in raw)

    # noise, all pre-drawn: demand per (product, period), then search series
    demand_noise = tuple(tuple(_mean_one(rng, DEMAND_SIGMA) for _ in range(PERIODS)) for _ in range(n))
    ts = list(range(1 - PRESEASON, PERIODS + 1))

    def D(g, t):
        d = seg_base[g] * (1.0 + seg_trend[g]) ** (t - 1)
        return d * festival_uplift[g] if t == festival_period else d

    search_p, blips = [], []
    for pr in products:
        blip_t = rng.choice(ts[:PRESEASON]) if rng.random() < BLIP_PROB else None
        blip_m = rng.uniform(*BLIP) if blip_t is not None else 1.0
        row = []
        for t in ts:
            a = pr.appeal_at(t)
            v = SEARCH_PER_UNIT * pr.search_ratio * D(pr.segment, t) * a / (1.0 + a) * _mean_one(rng, SEARCH_SIGMA)
            if pr.launch:
                v *= (1.0 + search_drift[int(pr.pid[1:]) - 1]) ** (t - 1)
            if t == blip_t:
                v *= blip_m
            row.append(int(round(v)))
        if blip_t is not None:
            blips.append((pr.pid, blip_t))
        search_p.append(tuple(row))
    search_g = tuple(tuple(int(round(SEARCH_PER_UNIT * D(g, t) * _mean_one(rng, SEARCH_SIGMA))) for t in ts)
                     for g in range(n_seg))

    margins = sorted((pr.p - pr.w0) * pr.house_mid for pr in products if not pr.launch)
    k = len(margins)
    median = (margins[(k - 1) // 2] + margins[k // 2]) / 2
    filler_profit = float(round(rng.uniform(*FILLER_LEVEL) * median))
    margin = rng.uniform(*FILLER_MARGIN)
    filler_price = round(FILLER_PRICE * P, 2)
    filler_units = int(round(filler_profit / margin / filler_price))
    hrng = random.Random(f"season-history:{seed}")
    history = {"launches": _history_launches(hrng, seg_names, seg_base, seg_trend, festival_uplift,
                                             festival_period, hit_share, signal_sigma),
               "renewals": _history_renewals(hrng, memory_strength)}
    return SeasonScenario(
        seed=seed, category=category, price_level=P, volume_level=V, product_ids=pids,
        products=products, segment_names=seg_names, seg_base=seg_base, seg_trend=seg_trend,
        festival_period=festival_period, festival_uplift=festival_uplift, last_year_uplift=last_year,
        memory_strength=memory_strength, hit_share=hit_share, signal_sigma=signal_sigma,
        demand_noise=demand_noise, history=history, search_product=tuple(search_p), search_segment=search_g,
        blips=tuple(blips), filler_name=f"Store-brand {labels[0]}", filler_profit=filler_profit,
        filler_units=filler_units, filler_revenue=round(filler_units * filler_price, 2))
