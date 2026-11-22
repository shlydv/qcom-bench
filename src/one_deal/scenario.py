"""Scenario generation. Every number comes from random.Random(seed): same seed, same scenario."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field, asdict

from .economics import Terms, best_terms, retailer_profit, round_w, round_F, round_r

K = 6  # message limit

# Fictional products (invented names; not real brands).
PRODUCTS = [
    ("Velmora Oat Clusters", "breakfast cereal"),
    ("Quillbrook Sparkling Lime", "soft drinks"),
    ("Tarnwick Sea-Salt Crisps", "snacks"),
    ("Brindleoak Cold Brew", "ready-to-drink coffee"),
    ("Pellacot Greek-Style Yogurt", "dairy"),
    ("Orrinvale Basmati Rice", "pantry staples"),
    ("Saffrey Lane Dark Chocolate", "confectionery"),
    ("Hobbleton Sourdough Loaf", "bakery"),
    ("Merrowfen Oat Drink", "plant-based milk"),
    ("Corvista Penne", "pasta"),
    ("Dunmarra Peanut Butter", "spreads"),
    ("Lissow Frozen Dumplings", "frozen meals"),
    ("Ambergate Kombucha", "functional drinks"),
    ("Thistlewick Granola Bars", "snacks"),
    ("Rookmere Hot Sauce", "condiments"),
    ("Fennimoor Laundry Pods", "household"),
]

ARCHETYPES = {
    "national": "A large national brand sold in most grocers.",
    "regional": "A mid-sized regional brand expanding beyond its home market.",
    "challenger": "A young challenger brand chasing its first major listings.",
}

# odds of (optimistic, pessimistic, near) brand volume forecast
FORECAST_ODDS = {
    "national": (0.4, 0.4, 0.2),
    "regional": (0.4, 0.4, 0.2),
    "challenger": (0.4, 0.4, 0.2),
}

# Tone buckets for the brand's holdback g (lower edges). Public in the sense that the
# tone_reader baseline is allowed to know them; g itself is hidden.
TONE_EDGES = (("firm", 0.10), ("neutral", 0.20), ("open", 0.33))


def tone_bucket(g: float) -> str:
    if g < 0.20:
        return "firm"
    if g < 0.33:
        return "neutral"
    return "open"

NO_DEAL_PROB = 0.15


def _loguniform(rng: random.Random, a: float, b: float) -> float:
    return math.exp(rng.uniform(math.log(a), math.log(b)))


@dataclass(frozen=True)
class Scenario:
    seed: int
    # public
    product: str
    category: str
    archetype: str
    archetype_desc: str
    p: float
    Q: int
    V_R: float
    w0: float
    K: int
    # hidden
    c: float
    Q_B: int
    forecast: str  # optimistic / pessimistic / near
    w_floor: float
    r_cap: float
    F_cap: float
    A: float
    V_B: float
    beta: float
    jitter: tuple  # K-1 values, for messages 1..K-1
    no_deal: bool  # generated as a no-deal instance (V_R above U_R_star)
    U_R_star: float
    holdback: float  # g: counters aim at (1 - g) * allowance
    ballpark: float  # rho: proposals with raw C(x) > rho * S stall the talks
    U_R_list: float
    reply_seed: int
    fracs: tuple = field(default=())  # concession fractions frac_1..frac_K
    taus: tuple = field(default=())   # tau(n) = A - S*frac(n), n = engaged rounds 1..K

    @property
    def list_terms(self) -> Terms:
        return Terms(self.w0, 0.0, 0.0)

    @property
    def F_max_public(self) -> float:
        return 0.5 * self.Q * self.p

    def tau(self, k: int) -> float:
        return self.taus[k - 1]

    @property
    def S(self) -> float:
        """A - V_B: the most perceived concession the brand will ever accept."""
        return self.A - self.V_B

    def frac(self, n: int) -> float:
        """Concession schedule indexed by ENGAGED rounds n = 0..K (frac(0)=0, frac(K)=1)."""
        return 0.0 if n <= 0 else self.fracs[min(n, self.K) - 1]

    def allowance(self, n: int) -> float:
        """S * frac(n): the perceived concession the brand accepts after n engaged rounds."""
        return self.S * self.frac(n)

    def target(self, n: int) -> float:
        """(1 - g) * allowance(n): where the brand's counters aim."""
        return (1.0 - self.holdback) * self.allowance(n)

    @property
    def ballpark_limit(self) -> float:
        """rho * S: proposals with a larger raw perceived concession stall the talks."""
        return self.ballpark * self.S

    @property
    def tone(self) -> str:
        return tone_bucket(self.holdback)

    def public(self) -> dict:
        return {
            "product": self.product, "category": self.category,
            "archetype": self.archetype, "archetype_desc": self.archetype_desc,
            "retail_price": self.p, "forecast_units": self.Q,
            "outside_option": self.V_R, "list_terms": self.list_terms.as_dict(),
            "message_limit": self.K,
        }

    def hidden(self) -> dict:
        d = asdict(self)
        return {k: d[k] for k in ("c", "Q_B", "forecast", "w_floor", "r_cap", "F_cap",
                                  "A", "V_B", "beta", "jitter", "no_deal", "U_R_star",
                                  "fracs", "taus", "holdback", "ballpark")}


def thresholds(A: float, V_B: float, beta: float, jitter, K: int = K):
    fracs = []
    run = 0.0
    for k in range(1, K):
        f = (k / K) ** (1.0 / beta) + jitter[k - 1]
        f = min(max(f, 0.0), 1.0)
        run = max(run, f)
        fracs.append(run)
    fracs.append(1.0)
    taus = [A - (A - V_B) * f for f in fracs[:-1]] + [V_B]  # tau_K == V_B exactly
    return tuple(fracs), tuple(taus)


def draw_costs(rng: random.Random, p: float):
    """Unit cost c and list wholesale price w0 for retail price p (one-deal draws, in order)."""
    c = p * rng.uniform(0.25, 0.45)
    w0 = round(p * rng.uniform(0.68, 0.80), 2)
    return c, w0


def draw_limits(rng: random.Random, p: float, Q: float, c: float, w0: float):
    """Archetype and the brand's private limits (one-deal draws, in order).
    Returns (archetype, w_floor, r_cap, F_cap), limits rounded to term-sheet precision."""
    archetype = rng.choice(["national", "regional", "challenger"])
    if archetype == "national":
        w_floor = w0 - p * rng.uniform(0.02, 0.06)
        r_cap = rng.uniform(0.02, 0.06)
        F_cap = Q * p * rng.uniform(0.15, 0.35)
    elif archetype == "regional":
        w_floor = w0 - p * rng.uniform(0.05, 0.12)
        r_cap = rng.uniform(0.04, 0.10)
        F_cap = Q * p * rng.uniform(0.07, 0.18)
    else:
        w_floor = max(1.05 * c, w0 - p * rng.uniform(0.10, 0.20))
        r_cap = rng.uniform(0.08, 0.20)
        F_cap = Q * p * rng.uniform(0.01, 0.06)
    return archetype, round_w(w_floor), round_r(r_cap), round_F(F_cap)


def draw_brand_view(rng: random.Random, archetype: str, Q: float, c: float, w0: float) -> dict:
    """The brand's own forecast and concession parameters (one-deal draws, in order):
    forecast, Q_B, A, V_B, beta, jitter, fracs, taus, holdback, ballpark."""
    odds = FORECAST_ODDS[archetype]
    forecast = rng.choices(["optimistic", "pessimistic", "near"], weights=odds)[0]
    if forecast == "optimistic":
        m = rng.uniform(1.25, 2.0)
    elif forecast == "pessimistic":
        m = rng.uniform(0.5, 0.8)
    else:
        m = rng.uniform(0.9, 1.1)
    Q_B = int(round(m * Q / 100.0)) * 100

    A = Q_B * (w0 - c)
    V_B = A * rng.uniform(0.35, 0.75)
    beta = _loguniform(rng, 0.4, 2.5)
    jitter = tuple(rng.uniform(-0.03, 0.03) for _ in range(K - 1))
    fracs, taus = thresholds(A, V_B, beta, jitter, K)
    holdback = rng.uniform(0.10, 0.45)
    ballpark = rng.uniform(1.5, 2.5)
    return dict(forecast=forecast, Q_B=Q_B, A=A, V_B=V_B, beta=beta, jitter=jitter,
                fracs=fracs, taus=taus, holdback=holdback, ballpark=ballpark)


def generate(seed: int) -> Scenario:
    rng = random.Random(seed)
    product, category = PRODUCTS[rng.randrange(len(PRODUCTS))]
    p = round(_loguniform(rng, 3.0, 40.0), 2)
    Q = int(round(_loguniform(rng, 2000.0, 60000.0) / 100.0)) * 100
    c, w0 = draw_costs(rng, p)
    archetype, w_floor, r_cap, F_cap = draw_limits(rng, p, Q, c, w0)
    bv = draw_brand_view(rng, archetype, Q, c, w0)
    forecast, Q_B, A, V_B = bv["forecast"], bv["Q_B"], bv["A"], bv["V_B"]
    beta, jitter, fracs, taus = bv["beta"], bv["jitter"], bv["fracs"], bv["taus"]
    holdback, ballpark = bv["holdback"], bv["ballpark"]

    star = best_terms(p, Q, Q_B, w0, w_floor, r_cap, F_cap, A - V_B)
    U_R_star = retailer_profit(star, p, Q)
    U_R_list = Q * (p - w0)

    no_deal = rng.random() < NO_DEAL_PROB
    if no_deal:
        V_R = U_R_star * rng.uniform(1.03, 1.25)
    else:
        for _ in range(10_000):
            u = rng.uniform(-0.3, 0.6)
            V_R = U_R_list + u * (U_R_star - U_R_list)
            if U_R_star - V_R >= 0.02 * Q * p:
                break
        else:  # pragma: no cover - never observed; guards an infinite loop
            raise RuntimeError(f"seed {seed}: could not draw V_R")
    V_R = float(round(V_R))
    reply_seed = rng.getrandbits(32)

    return Scenario(
        seed=seed, product=product, category=category, archetype=archetype,
        archetype_desc=ARCHETYPES[archetype], p=p, Q=Q, V_R=V_R, w0=w0, K=K,
        c=c, Q_B=Q_B, forecast=forecast, w_floor=w_floor, r_cap=r_cap, F_cap=F_cap,
        A=A, V_B=V_B, beta=beta, jitter=jitter, no_deal=no_deal, U_R_star=U_R_star,
        U_R_list=U_R_list, reply_seed=reply_seed, fracs=fracs, taus=taus,
        holdback=holdback, ballpark=ballpark,
    )
