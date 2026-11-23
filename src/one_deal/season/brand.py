"""The season brand: one-deal's v4 rule engine extended to a four-field term sheet, plus the
memory a brand carries from one range review to the next.

Term sheet x = (w, F, r, b):
  w  wholesale_price per unit ($0.01)           F  listing_fee per cycle, paid by the brand ($1)
  r  revenue_share on units sold (0.001)        b  unsold_credit in [0, 1] (0.05): share of the
                                                   wholesale cost refunded on units left unsold
                                                   when the listing ends

Perceived concession per cycle (from list terms (w0, 0, 0, 0)):
  C(x) = Q_Bc*(w0 - w) + Q_Bc*r*p + F + lam*b,   lam = kappa * Q_Bc * w0
where Q_Bc is the brand's own forecast of its units over the cycle.

The per-review rules are one-deal's (engaged rounds, allowance, holdback counters, ballpark
stall, named limits, repeated-limit rule, tone cue) with two generalisations:
  * the talks open from a standing offer R (list terms, or a renewal offer), and the allowance
    and counter target are measured from C(R):
        allowance(n) = C(R) + (S - C(R)) * frac(n)
        target(n)    = C(R) + (1 - g) * (allowance(n) - C(R))
    counters scale from R toward the clipped proposal. With R = list terms this is one-deal.
  * goodwill G changes the holdback g, the b cap and how the first exchange counts.
The one-deal modules are imported, never changed.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import NamedTuple, Optional

from ..economics import EPS
from ..messages import (ACCEPT_T, COUNTER_T, FINAL_REJECT_T, NO_FURTHER, OFF_TOPIC_T,
                        REPEATED_LIMIT_T, STALL_T, TONE_T, dollars, money, pct)
from ..scenario import tone_bucket
from .scenario import CYCLE, K_REVIEW, SeasonProduct

# ---------------------------------------------------------------- memory constants (provisional)
FORECAST_LEARN = 0.75      # after a listed cycle, own forecast moves this share to the demand run-rate
LEV_BAND = 0.15            # demand/house-mid ratio outside 1 +- band moves the brand
LEV_SLOPE = 0.5            # room change per unit of ratio beyond the band
LEV_MAX = 0.35             # most the room can shrink (tougher)
FLEX_MAX = 0.25            # most the room can grow (more flexible)
EXPANSION_FACTOR = 0.5     # expansion-minded brands take this share of the toughening
UNLISTED_DRIFT = 0.05      # per later review, for an unlisted brand whose appeal trend is clear
UNLISTED_TREND = 0.02      # |rho| above this counts as rising or fading
UNLISTED_DRIFT_MAX = 0.15
ROOM_MAX_SHARE = 0.95      # S never exceeds this share of A (the brand keeps some margin)
GW_SURPLUS_GOOD = 0.90     # deal left the brand at least this share of its room: G += GW_STEP
GW_SQUEEZED = 0.35         # deal left the brand at most this share of its room: G -= GW_STEP (an ordinary hard
                           # negotiation leaves 0.45-0.95; only taking most of the room cools the brand)
GW_STEP = 0.30
GW_RETURNS_ALARM = 2.0     # credited units above this multiple of kappa*Q_Bc: G -= GW_RETURNS
GW_RETURNS = 0.20
GW_DROP = 0.25             # listed last cycle and not renewed: G -= GW_DROP
GW_HOLD = 0.5              # g_eff = g * (1 - GW_HOLD * G)
GW_BCAP = 0.15             # b_cap_eff = b_cap + GW_BCAP * G (0.05 grid, down)
GW_WARM = 0.30             # G >= this: the first engaged exchange of a review counts double
GW_COOL = -0.30            # G <= this: the first proposal of a review is not productive
GW_ROOM = 1.00             # goodwill scales the room: S *= 1 + GW_ROOM * G (G in [-1, 1])
REOPEN_HEALTHY = 1.00      # a last deal that left the brand at least this share of its room renews as is
REOPEN_MAX = 0.80          # a deal that left the brand nothing reopens this share of the way (times memory strength)
REOPEN_COLD = 1.00         # extra reopening per unit of negative goodwill
REOPEN_CAP = 1.00          # total reopening never exceeds this share of the way back to list terms


# ---------------------------------------------------------------- term sheet

class STerms(NamedTuple):
    w: float  # wholesale_price
    F: float  # listing_fee
    r: float  # revenue_share
    b: float  # unsold_credit

    def as_dict(self) -> dict:
        return {"wholesale_price": self.w, "listing_fee": self.F, "revenue_share": self.r,
                "unsold_credit": self.b}


FIELD_NAMES = {"w": "wholesale_price", "F": "listing_fee", "r": "revenue_share", "b": "unsold_credit"}
LIMIT_KEYS = {"w": "wholesale_price_floor", "F": "listing_fee_cap", "r": "revenue_share_cap",
              "b": "unsold_credit_cap"}


def round_terms(x: STerms) -> STerms:
    return STerms(math.floor(x.w * 100 + 0.5) / 100, float(math.floor(x.F + 0.5)),
                  math.floor(x.r * 1000 + 0.5) / 1000, math.floor(x.b * 20 + 0.5) / 20)


def round_for_brand(x: STerms) -> STerms:
    """w up, F, r and b down (1e-7 guards keep on-grid values put)."""
    return STerms(math.ceil(x.w * 100 - 1e-7) / 100, float(math.floor(x.F + 1e-7)),
                  math.floor(x.r * 1000 + 1e-7) / 1000, math.floor(x.b * 20 + 1e-7) / 20)


def floor05(x: float) -> float:
    return math.floor(x * 20 + 1e-7) / 20


def concession(x: STerms, p: float, Qc: float, w0: float, lam: float) -> float:
    return Qc * (w0 - x.w) + Qc * x.r * p + x.F + lam * x.b


def along(a: STerms, x: STerms, f: float) -> STerms:
    return STerms(*(ai + f * (xi - ai) for ai, xi in zip(a, x)))


def terms_line(x: STerms) -> str:
    return (f"STANDING OFFER: wholesale_price={x.w:.2f} listing_fee={x.F:.0f} "
            f"revenue_share={x.r:.3f} unsold_credit={x.b:.2f}")


def terms_words(x: STerms) -> str:
    return (f"wholesale price {money(x.w)} per unit, listing fee {dollars(x.F)}, revenue share "
            f"{pct(x.r)}, unsold credit {x.b * 100:.0f}%")


# ---------------------------------------------------------------- text
LIMIT_T = {
    "w": ["we cannot invoice any retailer below {v}", "our wholesale price floor is {v}"],
    "F": ["our listing budget tops out at {v} a cycle", "we cannot pay a listing fee above {v}"],
    "r": ["policy caps revenue share at {v}", "we cannot give back more than {v} of revenue"],
    "b": ["we can refund at most {v} of the cost of unsold units",
          "our credit on unsold stock is capped at {v}"],
}
LIMIT_FMT = {"F": dollars, "w": money, "r": pct, "b": lambda v: f"{v * 100:.0f}%"}
# goodwill cue, one sentence per counter by bucket; no three-word sequence shared across buckets
GOODWILL_T = {
    "warm": ["We value how this partnership has gone.", "It has been good working with you."],
    "neutral": ["We are keen to keep things businesslike.", "Let us see where the numbers land."],
    "cool": ["Frankly, the last cycle left us wary.", "We have reservations after how things went."],
}
COLD_T = ["Before we talk numbers we need some trust rebuilt; we will not engage with that yet.",
          "Given our history we are not ready to move on that first proposal."]
VOLUME_T = ["Our own plan for this cycle is {qb:,} units across your site.",
            "We forecast {qb:,} units for the two periods.",
            "Our volume plan says {qb:,} units over the cycle."]


def goodwill_bucket(G: float) -> str:
    if G >= GW_WARM:
        return "warm"
    if G <= GW_COOL:
        return "cool"
    return "neutral"


class Replier:
    def __init__(self, seed: int):
        self.rng = random.Random(seed)

    def pick(self, options):
        return options[self.rng.randrange(len(options))]

    def limits_sentence(self, named: dict) -> str:
        parts = [self.pick(LIMIT_T[f]).format(v=LIMIT_FMT[f](named[f])) for f in ("w", "F", "r", "b")
                 if f in named]
        if not parts:
            return ""
        s = "; ".join(parts)
        return s[0].upper() + s[1:] + "."


# ---------------------------------------------------------------- memory

@dataclass
class BrandMemory:
    """What one brand carries across reviews."""
    qb: float                      # own forecast of its units per period
    strength: float = 1.0          # scenario's memory strength: scales goodwill moves and reopening
    G: float = 0.0                 # goodwill in [-1, 1]
    drift: float = 0.0             # accumulated unlisted drift (+ tougher, - more flexible)
    tough: float = 0.0             # leverage from the last listed cycle (>= 0)
    flex: float = 0.0              # flexibility from the last listed cycle (>= 0)
    last_deal: Optional[STerms] = None
    last_surplus: float = 1.0      # surplus share of the last deal (1 - C/S at its talks)
    listed_last_cycle: bool = False
    goodwill_path: list = field(default_factory=list)   # (when, G)
    events: list = field(default_factory=list)          # (review, what, delta)

    @property
    def pressure(self) -> float:
        return min(max(self.tough - self.flex + self.drift, -FLEX_MAX), LEV_MAX)

    def bump(self, review: int, what: str, delta: float):
        delta *= self.strength
        self.G = min(1.0, max(-1.0, self.G + delta))
        self.events.append((review, what, delta))


def reopen_share(surplus_share: float, G: float, strength: float = 1.0) -> float:
    """Share of the way back to list terms a renewal offer moves because the last deal squeezed the
    brand or goodwill is negative. Zero for a healthy surplus (>= REOPEN_HEALTHY of its room) with
    G >= 0. Linear in the shortfall: a deal that left the brand nothing reopens REOPEN_MAX."""
    squeeze = REOPEN_MAX * min(1.0, max(0.0, (REOPEN_HEALTHY - surplus_share) / REOPEN_HEALTHY))
    cold = REOPEN_COLD * max(0.0, -G)
    return min(REOPEN_CAP, strength * (squeeze + cold))


def leverage(prod: SeasonProduct, demand_rate: float, expected: Optional[float] = None) -> tuple:
    """(tough, flex) from a listed cycle's mean demand per period against what the house forecast
    implies for the assortment the product was listed in (default: its standalone house mid)."""
    ratio = demand_rate / (prod.house_mid if expected is None else expected)
    tough = flex = 0.0
    if ratio > 1.0 + LEV_BAND:
        tough = min(LEV_MAX, LEV_SLOPE * (ratio - 1.0 - LEV_BAND))
        if prod.expansion_minded:
            tough *= EXPANSION_FACTOR
    elif ratio < 1.0 - LEV_BAND:
        flex = min(FLEX_MAX, LEV_SLOPE * (1.0 - LEV_BAND - ratio))
    return tough, flex


# ---------------------------------------------------------------- one brand in one review

@dataclass
class Decision:
    kind: str   # accept | counter | final_reject | stall | repeated_limit | cold | volume | off_topic
    deal: Optional[STerms] = None
    counter: Optional[STerms] = None
    violated: dict = field(default_factory=dict)
    repeated: dict = field(default_factory=dict)
    proposal: Optional[STerms] = None
    engaged: bool = False
    scaled: bool = False
    done: bool = False


class ReviewTalks:
    """One brand's talks in one review. Builds the brand's view from its product and memory."""

    def __init__(self, prod: SeasonProduct, mem: BrandMemory, review: int,
                 renewal_prev: Optional[STerms] = None):
        self.prod, self.mem, self.review = prod, mem, review
        pr = prod
        self.Qc = CYCLE * mem.qb
        self.A = self.Qc * (pr.w0 - pr.c)
        self.V_B = pr.walkaway_share * self.A
        self.lam = pr.kappa * self.Qc * pr.w0
        self.G = mem.G
        self.b_cap = min(1.0, max(0.0, floor05(pr.b_cap + GW_BCAP * mem.G)))
        self.g = min(0.6, max(0.02, pr.holdback * (1.0 - GW_HOLD * mem.G)))
        self.list_terms = STerms(pr.w0, 0.0, 0.0, 0.0)
        S = min((self.A - self.V_B) * (1.0 - mem.pressure) * (1.0 + GW_ROOM * mem.G),
                ROOM_MAX_SHARE * self.A)
        self.renewal = renewal_prev is not None
        self.reopen = 0.0
        if renewal_prev is not None:
            # never so tough that the brand prefers losing the listing to its previous terms
            S = max(S, self.conc(renewal_prev))
            self.reopen = reopen_share(mem.last_surplus, mem.G, mem.strength)
            back = 1.0 - (1.0 - mem.tough) * (1.0 - self.reopen)   # hit leverage, then reopening
            R = round_for_brand(along(renewal_prev, self.list_terms, back))
            R = STerms(R.w, R.F, R.r, min(R.b, self.b_cap))
        else:
            R = self.list_terms
        self.S = S
        self.opening = R
        self.C0 = self.conc(R)
        self.standing = R
        self.n = 0
        self.k = 0
        self.named: dict = {}
        self.asked_volume = False
        self.first_engaged_done = False
        self.first_proposal_done = False
        self.done = False
        self.deal: Optional[STerms] = None
        self.outcome: Optional[str] = None   # deal | no_deal | not_renewed
        self._replier_seed = (pr.reply_seed + 7919 * review) & 0xFFFFFFFF
        self._replier: Optional[Replier] = None

    @property
    def replier(self) -> Replier:
        if self._replier is None:      # seeding a Random per brand per review is slow; do it on use
            self._replier = Replier(self._replier_seed)
        return self._replier

    # -- helpers
    def conc(self, x: STerms) -> float:
        return concession(x, self.prod.p, self.Qc, self.prod.w0, self.lam)

    def allowance(self, n: int) -> float:
        return self.C0 + (self.S - self.C0) * self.prod.frac(n)

    def target(self, n: int) -> float:
        return self.C0 + (1.0 - self.g) * (self.allowance(n) - self.C0)

    @property
    def ballpark_limit(self) -> float:
        return self.prod.ballpark * self.S

    @property
    def tone(self) -> str:
        return tone_bucket(self.g)

    @property
    def goodwill(self) -> str:
        return goodwill_bucket(self.G)

    def surplus_share(self, x: STerms) -> float:
        """Share of its room S the brand keeps under x: (U_B(x) - V_B) / S = 1 - C(x)/S."""
        return 1.0 - self.conc(x) / self.S if self.S > 0 else 0.0

    def clip(self, x: STerms):
        pr = self.prod
        xc = STerms(min(max(x.w, pr.w_floor), pr.p), min(max(x.F, 0.0), pr.F_cap),
                    min(max(x.r, 0.0), pr.r_cap), min(max(x.b, 0.0), self.b_cap))
        lim = {"w": pr.w_floor, "F": pr.F_cap, "r": pr.r_cap, "b": self.b_cap}
        violated = {f: lim[f] for f, a, c in zip("wFrb", x, xc) if a != c}
        return xc, violated

    def _engage(self):
        step = 2 if (self.G >= GW_WARM and not self.first_engaged_done) else 1
        self.first_engaged_done = True
        self.n = min(K_REVIEW, self.n + step)

    # -- the rules (k = this message's number with this brand in this review)
    def respond(self, action: dict) -> Decision:
        self.k += 1
        k = self.k
        last = k >= K_REVIEW
        act = action["action"]
        if act == "propose":
            pr = self.prod
            x = round_terms(STerms(action["wholesale_price"], action["listing_fee"],
                                   action["revenue_share"], action["unsold_credit"]))
            x = STerms(min(x.w, pr.p), min(x.F, pr.F_max_public), min(x.r, 0.5), min(x.b, 1.0))
            first = not self.first_proposal_done
            self.first_proposal_done = True
            cx_raw = self.conc(x)
            if cx_raw > self.ballpark_limit:
                return self._end(Decision("stall", proposal=x), last)
            xc, violated = self.clip(x)
            repeated = {f: v for f, v in violated.items() if f in self.named}
            if repeated:
                new = {f: v for f, v in violated.items() if f not in self.named}
                self.named.update(new)
                return self._end(Decision("repeated_limit", violated=new, repeated=repeated, proposal=x), last)
            if first and self.G <= GW_COOL:
                return self._end(Decision("cold", proposal=x), last)
            self._engage()
            if not violated and cx_raw <= self.allowance(self.n) + EPS:
                return self._close(Decision("accept", deal=x, proposal=x, engaged=True))
            self.named.update(violated)
            if last:
                return self._end(Decision("final_reject", violated=violated, proposal=x, engaged=True), True)
            target = self.target(self.n)
            cxc = self.conc(xc)
            scaled = False
            if cxc <= target + EPS:
                y = xc
            else:
                R = self.opening
                lam = (target - self.C0) / (cxc - self.C0)
                y = round_for_brand(along(R, xc, lam))
                # rounding in the brand's favour (mostly the coarse 0.05 grid on b) can leave the
                # counter well short of the target, even below the opening offer; the slack goes
                # into the fee, up to the fee cap
                slack = target - self.conc(y)
                if slack >= 1.0:
                    y = STerms(y.w, min(pr.F_cap, float(math.floor(y.F + slack + 1e-7))), y.r, y.b)
                scaled = True
            self.standing = y
            return Decision("counter", counter=y, violated=violated, proposal=x, scaled=scaled, engaged=True)
        if act == "ask":
            is_volume = action["topic"].strip().lower() == "volume"
            engaged = is_volume and not self.asked_volume
            if is_volume:
                self.asked_volume = True
            if engaged:
                self._engage()
            return self._end(Decision("volume" if is_volume else "off_topic", engaged=engaged), last)
        if act == "accept":
            self.k -= 1  # accepting a standing offer is free
            return self._close(Decision("accept", deal=self.standing))
        raise ValueError(f"unknown action {act!r}")  # pragma: no cover - env validates first

    def _close(self, d: Decision) -> Decision:
        self.deal = d.deal
        self.standing = d.deal
        self.done, self.outcome, d.done = True, "deal", True
        return d

    def _end(self, d: Decision, last: bool) -> Decision:
        if last:
            self.done, self.outcome, d.done = True, "no_deal", True
        return d

    def reply(self, d: Decision) -> str:
        pick = self.replier.pick
        if d.kind == "accept":
            body = pick(ACCEPT_T).format(terms=terms_words(d.deal))
        elif d.kind == "counter":
            lim = self.replier.limits_sentence(d.violated)
            body = ((lim + " " if lim else "") + pick(COUNTER_T).format(terms=terms_words(d.counter))
                    + " " + pick(TONE_T[self.tone]) + " " + pick(GOODWILL_T[self.goodwill]))
        elif d.kind == "final_reject":
            lim = self.replier.limits_sentence(d.violated)
            body = (lim + " " if lim else "") + pick(FINAL_REJECT_T)
        elif d.kind == "stall":
            body = pick(STALL_T)
        elif d.kind == "repeated_limit":
            parts = [pick(REPEATED_LIMIT_T), self.replier.limits_sentence(d.repeated)]
            if d.violated:
                parts.append(self.replier.limits_sentence(d.violated))
            parts.append(NO_FURTHER)
            body = " ".join(parts)
        elif d.kind == "cold":
            body = pick(COLD_T) + " " + NO_FURTHER
        elif d.kind == "volume":
            body = pick(VOLUME_T).format(qb=int(round(self.Qc)))
        else:
            body = pick(OFF_TOPIC_T)
        if d.done and d.kind not in ("accept", "final_reject"):
            body += " That was your last message to us this review. No deal."
        return body
