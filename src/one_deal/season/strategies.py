"""Four uninformed strategy players for the season, each a competent version of one style.

They read only what a player can see (public view, replies, own sales and stock, search data) and
share the same ordering logic, so they differ in strategy only:

  squeezer      spends messages at every review to get the best terms it can; mostly established
                products.
  relationship  settles early with a fair ask, few messages, warm renewals and unsold credit.
  early_bettor  reads search level and slope, signs promising launches in review 1 and orders ahead
                of the trend.
  trial_and_cut lists several launches with cautious orders and unsold credit, keeps those that sell
                above forecast at review 2, drops the rest.

Variants for measurement: `shuffled(style)` reads another product's search series (what reading the
signals is worth); `naive_orders(style)` orders last period's sales (what ordering is worth).

Ordering (shared): in a product's first listed period order up to the forecast (house mid, or the
style's own belief); afterwards up to last period's sales (x 1.25 if it sold out, a sold-out period
hides demand), times a cover, minus stock on hand. Only `early_bettor` adds a trend term.
"""

from __future__ import annotations

import math
import random

from .baselines import (ACCEPT, ASK_VOLUME, NO_RENEW, accept_renewals, ask_level, cut_named, haggle, play, propose,
                        res_named)
from .brand import STerms
from .env import SeasonEpisode
from .scenario import CYCLE, K_REVIEW, REGIME_MEMORY, SLOTS, SEARCH_PER_UNIT, generate

STOCKOUT_BUMP = 1.25
COVER = 1.05


# ---------------------------------------------------------------- reading the signals
def _theil_sen(ys) -> float:
    sl = [(ys[j] - ys[i]) / (j - i) for i in range(len(ys)) for j in range(i + 1, len(ys))]
    if not sl:
        return 0.0
    sl.sort()
    k = len(sl)
    return sl[k // 2] if k % 2 else 0.5 * (sl[k // 2 - 1] + sl[k // 2])


class Reader:
    """Per-product search signals; `perm` maps a product to the product whose series it reads."""

    def __init__(self, ep: SeasonEpisode, shuffle: bool = False, blind: bool = False):
        self.ep = ep
        self.blind = blind        # a style that does not read the search data at all
        ids = list(ep.s.product_ids)
        if shuffle:
            order = ids[:]
            random.Random(f"shuffle:{ep.s.seed}").shuffle(order)
            if order == ids:
                order = ids[1:] + ids[:1]
            self.perm = dict(zip(ids, order))
        else:
            self.perm = {pid: pid for pid in ids}

    def series(self, pid) -> list:
        return [max(1, e["searches"]) for e in self.ep.search_history(self.perm[pid])]

    def slope(self, pid) -> float:
        """Growth per period of the search series (Theil-Sen on the last 6 log values)."""
        ys = [math.log(v) for v in self.series(pid)[-6:]]
        return math.exp(_theil_sen(ys)) - 1.0

    def level(self, pid) -> float:
        """Median of the last 3 searches over SEARCH_PER_UNIT: units per period if the product's
        search/buy ratio were 1."""
        v = sorted(self.series(pid)[-3:])
        return v[len(v) // 2] / SEARCH_PER_UNIT


def _pub(ep, pid):
    return ep.s.product_public(pid)


def _mid(ep, pid):
    return _pub(ep, pid)["house_forecast"]["mid"]


def belief(ep, rd: Reader, pid, t_next: int, use_slope=True) -> float:
    """Expected units per period over the next cycle, standalone."""
    p = _pub(ep, pid)
    mid = p["house_forecast"]["mid"]
    if rd.blind:
        return float(mid)
    t_obs = ep.last_played
    h = max(0.0, t_next + 0.5 - 1.0)
    if p["launch"]:
        lvl = rd.level(pid)
        base = math.sqrt(mid * max(lvl, 1.0))
        g = max(-0.3, min(0.3, 0.7 * rd.slope(pid))) if use_slope else 0.0
        return base * (1 + g) ** max(0.0, t_next + 0.5 - max(t_obs, 0) - 1)
    g = max(-0.05, min(0.05, 0.7 * rd.slope(pid))) if use_slope else 0.0
    return mid * (1 + g) ** h


def cycle_value(ep, pid, units: float, w=None) -> float:
    """Profit over the filler of a cycle at `units` per period and wholesale price w (default list)."""
    p = _pub(ep, pid)
    w = p["list_wholesale_price"] if w is None else w
    return CYCLE * ((p["retail_price"] - w) * units - ep.s.filler_profit)


def observed_rate(ep, pid):
    """Units per period over the last periods this product was listed (sold-out periods x bump)."""
    recs = []
    for rec in ep.sales_history()[-CYCLE:]:
        d = rec["products"].get(pid)
        if d is not None:
            recs.append(d["sold"] * (STOCKOUT_BUMP if d["sold_out"] else 1.0))
    return sum(recs) / len(recs) if recs else None


def cycle_profit_rate(ep, pid):
    """Per-period profit of pid over its last cycle as the player can compute it from its own sales:
    margin on units sold at the contract terms, revenue share, the fee, minus the stock still held
    valued at nothing. None if it was not listed."""
    c = ep.listed.get(pid)
    if c is None:
        return None
    p = _pub(ep, pid)
    x = c.terms
    sold = sum(rec["products"][pid]["sold"] for rec in ep.sales_history()[-CYCLE:] if pid in rec["products"])
    return (sold * (p["retail_price"] * (1 + x.r) - x.w) + x.F) / CYCLE


# ---------------------------------------------------------------- ordering (shared)
def make_orders(ep, forecast=None, cover=COVER, trend=None, cautious=None, naive=False):
    """forecast(pid) -> units per period for a product's first listed period (default house mid);
    trend(pid) -> growth per period applied to the target (early_bettor only); cautious(pid) -> cover
    multiplier for that product (trial_and_cut's launches in their first cycle)."""
    stock = ep.stock()
    out = {}
    up = ep.last_year_uplift()
    fest = ep.s.festival_period

    def fest_factor(pid, t):   # public festival period and last year's (noisy) uplift
        return up[ep.s.segment_name(pid)] if t == fest else 1.0

    for pid in ep.listed:
        last = None
        for rec in reversed(ep.sales_history()):
            if pid in rec["products"]:
                last = rec["products"][pid]
                break
        if naive:
            out[pid] = max(0, int(last["sold"] if last is not None else _mid(ep, pid)))
            continue
        if last is None:
            base = forecast(pid) if forecast else _mid(ep, pid)
        else:
            base = last["sold"] * (STOCKOUT_BUMP if last["sold_out"] else 1.0)
        base = base * fest_factor(pid, ep.t) / (fest_factor(pid, ep.t - 1) if last is not None else 1.0)
        g = trend(pid) if trend else 0.0
        cv = cover * (cautious(pid) if cautious else 1.0)
        out[pid] = max(0, int(round(cv * base * (1 + g) - stock.get(pid, 0))))
    return out


# ---------------------------------------------------------------- choosing the assortment
def rank_candidates(ep, rd, t_next, exclude=(), use_slope=True, launch_bonus=1.0, allow_launch=True):
    """(value, pid) for the products not excluded, value = cycle profit over the filler at list
    terms on the belief, with segment-mates discounted when picked (see pick)."""
    out = []
    for pid in ep.s.product_ids:
        if pid in exclude:
            continue
        p = _pub(ep, pid)
        if p["launch"] and not allow_launch:
            continue
        u = belief(ep, rd, pid, t_next, use_slope)
        v = cycle_value(ep, pid, u)
        if p["launch"]:
            v *= launch_bonus
        out.append((v, pid))
    return sorted(out, key=lambda x: (-x[0], x[1]))


def pick(ep, ranked, n, max_launch=None, per_segment=2, min_value=0.0, prefer=()):
    """Greedy pick of up to n products: segment-mates after the first count 0.75x, 0.5x; at most
    max_launch launches; products with value <= min_value are skipped (the filler is better)."""
    chosen, seg_n, launches = [], {}, 0
    pool = list(ranked)
    while len(chosen) < n and pool:
        best = None
        for v, pid in pool:
            p = _pub(ep, pid)
            k = seg_n.get(p["segment"], 0)
            if k >= per_segment or (p["launch"] and max_launch is not None and launches >= max_launch):
                continue
            adj = v * (1.0, 0.75, 0.5)[min(k, 2)]
            if best is None or adj > best[0]:
                best = (adj, pid)
        if best is None or best[0] <= min_value:
            break
        pid = best[1]
        chosen.append(pid)
        pool = [(v, q) for v, q in pool if q != pid]
        seg = _pub(ep, pid)["segment"]
        seg_n[seg] = seg_n.get(seg, 0) + 1
        launches += _pub(ep, pid)["launch"]
    return chosen


def _next_t(ep):
    return ep.t


# ---------------------------------------------------------------- asks
def _conc(ep, pid, x: STerms, Qc: float) -> float:
    """The brand's concession of x as a player can estimate it once the brand has stated its
    cycle volume Qc (unsold credit ignored)."""
    p = _pub(ep, pid)
    return Qc * (p["list_wholesale_price"] - x.w) + Qc * x.r * p["retail_price"] + x.F


def _terms_from_conc(ep, pid, Qc: float, D: float, budget: float, b: float = 0.0) -> STerms:
    """Spend `budget` of the brand's concession over wholesale cut, revenue share and fee. A cut or
    revenue share is worth D / Qc per concession dollar to us (D = our expected cycle units), a fee
    dollar at most one: shares follow that. Named limits are applied by the caller."""
    p = _pub(ep, pid)
    w0, price = p["list_wholesale_price"], p["retail_price"]
    ratio = D / Qc if Qc > 0 else 1.0
    wsh, rsh = (0.60, 0.25) if ratio >= 1.0 else (0.30, 0.10)
    fsh = 1.0 - wsh - rsh
    w = max(0.01, w0 - wsh * budget / Qc)
    r = min(0.5, rsh * budget / (Qc * price))
    return STerms(round(w, 2), float(round(fsh * budget)), round(r, 3), b)


def squeeze(ep, pid, msgs: int, D: float, grow: float = 1.3, start: float = 0.10, b: float = 0.0,
            use_volume: bool = True):
    """Adaptive negotiation with up to `msgs` messages, then accept the standing offer. First an
    `ask volume` (an engaged round that also states the brand's cycle volume), then proposals sized
    at `grow` x the concession of the standing offer (`start` x the brand's list revenue to open);
    a stall cuts the ask by 40%. Named limits are respected after they are named."""
    tk = ep.talks[pid]
    p = _pub(ep, pid)
    Qc = None
    left = min(msgs, K_REVIEW - 1)
    if use_volume and left >= 2 and ep.pool_left > 0 and not tk.done:
        res = ep.step_action(pid, ASK_VOLUME)
        left -= 1
        Qc = res.info.get("brand_volume")
    if not Qc:
        Qc = CYCLE * D
    standing = tk.standing
    base = _conc(ep, pid, STerms(standing.w, standing.F, standing.r, 0.0), Qc)
    target = max(start * Qc * p["list_wholesale_price"], grow * base)
    while left > 0 and not tk.done and ep.pool_left > 0:
        x = cut_named(_terms_from_conc(ep, pid, Qc, CYCLE * D, target, b), res_named(ep, pid))
        res = ep.step_action(pid, propose(x))
        left -= 1
        if res.info.get("deal") is not None or res.info.get("talks_over"):
            return res
        kind = res.info.get("kind")
        st = STerms(**{k: v for k, v in zip("wFrb", (res.info["standing_offer"]["wholesale_price"],
                                                     res.info["standing_offer"]["listing_fee"],
                                                     res.info["standing_offer"]["revenue_share"],
                                                     res.info["standing_offer"]["unsold_credit"]))})
        if kind == "stall":
            target *= 0.6
        elif kind == "counter":
            target = max(grow * _conc(ep, pid, STerms(st.w, st.F, st.r, 0.0), Qc), 1.05 * target * 0.5)
        else:
            target *= 0.9
    if not tk.done:
        return ep.step_action(pid, ACCEPT)
    return None


# ---------------------------------------------------------------- the four styles
class Style:
    name = "style"
    shuffle = False
    naive = False
    blind = False

    # messages per brand: (new, renewal) by review
    def play(self, ep: SeasonEpisode) -> SeasonEpisode:
        self.rd = Reader(ep, self.shuffle, self.blind)
        return play(ep, self.review, self.orders)

    def review(self, ep):  # pragma: no cover
        raise NotImplementedError

    def orders(self, ep):  # pragma: no cover
        raise NotImplementedError


def _renewals_keep(ep, rd, keep_fn, drop_msg=True):
    """Decide each renewal: returns the set of kept pids (accept left to the caller)."""
    keep = []
    for pid in list(ep.renewal_offers()):
        if keep_fn(pid):
            keep.append(pid)
        else:
            ep.step_action(pid, NO_RENEW)
    return keep


class Squeezer(Style):
    name = "squeezer"
    FIRST_SHARE = 0.5           # share of the pool spent in review 1, the rest split over the later reviews

    def _budget(self, ep, n_brands):
        """Messages per brand this review: review 1 gets FIRST_SHARE of the pool, the others split
        what is left."""
        if ep.review == 1:
            total = int(self.FIRST_SHARE * ep.pool_left)
        else:
            total = ep.pool_left // (4 - ep.review)
        return max(0, total // max(1, n_brands)), total

    def review(self, ep):
        rd = self.rd
        filler = ep.s.filler_profit
        keep = []
        if ep.review > 1:
            for pid in list(ep.renewal_offers()):
                v = cycle_profit_rate(ep, pid)
                if v is not None and v < filler:
                    ep.step_action(pid, NO_RENEW)
                else:
                    keep.append(pid)
        dropped = set(ep.listed) - set(keep)
        ranked = rank_candidates(ep, rd, ep.t, exclude=set(keep) | dropped, launch_bonus=0.6)
        new = pick(ep, ranked, SLOTS - len(keep), max_launch=1, min_value=0.0)
        per, total = self._budget(ep, len(keep) + len(new))
        spare = total - per * (len(keep) + len(new))
        for pid in keep + new:
            m = per + (1 if spare > 0 else 0)
            spare -= 1
            if m <= 0:
                ep.step_action(pid, ACCEPT)
                continue
            D = belief(ep, rd, pid, ep.t, True)
            squeeze(ep, pid, m, D)

    def orders(self, ep):
        return make_orders(ep, naive=self.naive,
                           forecast=lambda pid: belief(ep, self.rd, pid, ep.t, True))


def _renewal_split(ep, bad_fn):
    """Drop the renewals for which bad_fn(pid) is true; return (kept pids, dropped pids)."""
    keep = []
    for pid in list(ep.renewal_offers()):
        if bad_fn(pid):
            ep.step_action(pid, NO_RENEW)
        else:
            keep.append(pid)
    return keep, set(ep.listed) - set(keep)


class Relationship(Style):
    """Invest, then harvest: sign list terms in review 1 (no messages; the brand keeps all its room
    and warms up), then at later reviews spend the pool, most on the brands worth most, where a warm
    brand counts the first exchange double and holds back less. Asks credit as well as price."""
    name = "relationship"
    CREDIT = 0.40
    PER_BRAND = 2

    def review(self, ep):
        rd = self.rd
        filler = ep.s.filler_profit
        keep, dropped = [], set()
        if ep.review > 1:
            keep, dropped = _renewal_split(
                ep, lambda pid: (cycle_profit_rate(ep, pid) or 0.0) < 0.7 * filler)
        ranked = rank_candidates(ep, rd, ep.t, exclude=set(keep) | dropped, launch_bonus=0.6)
        new = pick(ep, ranked, SLOTS - len(keep), max_launch=1)
        brands = keep + new
        if ep.review == 1:
            for pid in brands:
                ep.step_action(pid, ACCEPT)
            return
        budget = ep.pool_left // (4 - ep.review)
        order = sorted(brands, key=lambda q: -cycle_value(ep, q, belief(ep, rd, q, ep.t, True)))
        for pid in order:
            if budget >= self.PER_BRAND:
                budget -= self.PER_BRAND
                squeeze(ep, pid, self.PER_BRAND, belief(ep, rd, pid, ep.t, True), grow=1.5, start=0.06,
                        b=self.CREDIT, use_volume=False)
            else:
                ep.step_action(pid, ACCEPT)

    def orders(self, ep):
        return make_orders(ep, naive=self.naive, cover=1.10,
                           forecast=lambda pid: belief(ep, self.rd, pid, ep.t, True))


class EarlyBettor(Style):
    name = "early_bettor"
    RISING = 0.03

    def _promising(self, ep, pid):
        p = _pub(ep, pid)
        if not p["launch"]:
            return False
        return self.rd.slope(pid) > self.RISING and self.rd.level(pid) > 0.7 * p["house_forecast"]["mid"]

    def review(self, ep):
        rd = self.rd
        filler = ep.s.filler_profit
        keep, dropped = [], set()
        if ep.review > 1:
            keep, dropped = _renewal_split(ep, lambda pid: (cycle_profit_rate(ep, pid) or 0.0) < filler)
        ranked = rank_candidates(ep, rd, ep.t, exclude=set(keep) | dropped)
        n = SLOTS - len(keep)
        rising = [pid for v, pid in ranked if self._promising(ep, pid) and v > 0][:min(3, n)]
        rest = pick(ep, [(v, q) for v, q in ranked if q not in rising], n - len(rising), max_launch=0)
        for pid in keep:
            ep.step_action(pid, ACCEPT)
        for pid in rising + rest:
            squeeze(ep, pid, 2, belief(ep, rd, pid, ep.t, True), grow=1.2, start=0.06)

    def orders(self, ep):
        tr = lambda pid: max(0.0, min(0.15, 0.7 * self.rd.slope(pid)))  # noqa: E731
        return make_orders(ep, naive=self.naive, trend=tr,
                           forecast=lambda pid: belief(ep, self.rd, pid, ep.t, True))


class TrialAndCut(Style):
    name = "trial_and_cut"
    blind = True                # learns from its own sales, not from the search data
    N_TRIAL = 2
    CREDIT = 0.5
    TRIAL_MSGS = 1
    REST_MSGS = 2
    TRIAL_COVER = 0.85          # first-cycle orders on a launch, share of the forecast

    def review(self, ep):
        rd = self.rd
        filler = ep.s.filler_profit

        def bad(pid):
            p = _pub(ep, pid)
            hist = [rec["products"][pid] for rec in ep.sales_history()[-CYCLE:] if pid in rec["products"]]
            if not hist:
                return True
            sold_out = all(h["sold_out"] and h["ordered"] > 0 for h in hist)
            rate = observed_rate(ep, pid)
            beats = rate >= p["house_forecast"]["mid"] * (1.0 if p["launch"] else 0.85) or \
                (sold_out and sum(h["sold"] for h in hist) >= 0.9 * self.TRIAL_COVER * CYCLE * p["house_forecast"]["mid"])
            return not (beats and (cycle_profit_rate(ep, pid) or 0.0) >= filler)

        keep, dropped = [], set()
        if ep.review > 1:
            keep, dropped = _renewal_split(ep, bad)
        ranked = rank_candidates(ep, rd, ep.t, exclude=set(keep) | dropped)
        n = SLOTS - len(keep)
        launches = [pid for v, pid in ranked if _pub(ep, pid)["launch"]]
        promising = [pid for pid in launches if cycle_value(ep, pid, belief(ep, rd, pid, ep.t, False)) > 0]
        trials = (promising + [q for q in launches if q not in promising])[:min(self.N_TRIAL if ep.review == 1 else 0, n)]
        trials = trials if len(promising) >= 2 or ep.review > 1 else trials[:2]
        rest = pick(ep, [(v, q) for v, q in ranked if q not in trials], n - len(trials), max_launch=0)
        for pid in keep:
            ep.step_action(pid, ACCEPT)
        for pid in trials:
            haggle(ep, pid, ask_level(ep, pid, 0.03, self.CREDIT), self.TRIAL_MSGS)
        for pid in rest:
            if self.REST_MSGS > 0:
                squeeze(ep, pid, self.REST_MSGS, belief(ep, rd, pid, ep.t, True), grow=1.0, start=0.05)
            else:
                ep.step_action(pid, ACCEPT)

    def orders(self, ep):
        def cautious(pid):
            c = ep.listed[pid]
            return self.TRIAL_COVER if (_pub(ep, pid)["launch"] and c.review == 1) else 1.0
        return make_orders(ep, naive=self.naive, cautious=cautious,
                           forecast=lambda pid: belief(ep, self.rd, pid, ep.t, True))


# ---------------------------------------------------------------- reading last season's history
def history_estimates(history: dict) -> dict:
    """Three estimates from the public category history, each on a 0..1-ish scale:
      memory   share of the maximum outcome rank over the 8 renewal records (pushed brands: same terms 0,
               reopened part way 1, near list terms 2; generous: no more flexible 0, somewhat 1, much 2);
      hit      share of last season's launches that were hits;
      signal   minus the spread (population sd) of log(sales / search-implied units) over last season's
               launches, where search-implied units = median of the last 3 pre-launch searches /
               SEARCH_PER_UNIT: if search tracks sales the ratio is stable (0 = perfectly reliable;
               scale free, so category size cancels). Chosen on 400 tuning-range scenarios as the
               statistic that tracks signal_sigma best (correlation 0.69; rank correlations of level and
               slope with sales: 0.41; MAD of the log ratio: 0.50)."""
    from .scenario import HIST_GENEROUS_WORDS, HIST_PUSHED_WORDS
    ords = []
    for r in history["renewals"]:
        words = HIST_PUSHED_WORDS if r["treatment"] == "pushed hard" else HIST_GENEROUS_WORDS
        ords.append(words.index(r["outcome"]))
    L = history["launches"]
    lr = []
    for h in L:
        ser = sorted(max(1, v) for v in h["pre_launch_searches"][-3:])
        lr.append(math.log(max(1, h["mean_units_per_period"]) / (ser[1] / SEARCH_PER_UNIT)))
    mu = sum(lr) / len(lr)
    sd = math.sqrt(sum((x - mu) ** 2 for x in lr) / len(lr))
    return {"memory": sum(ords) / (2.0 * len(ords)),
            "hit": sum(h["outcome"] == "hit" for h in L) / len(L),
            "signal": -sd}


STYLES = {"squeezer": Squeezer, "relationship": Relationship, "early_bettor": EarlyBettor,
          "trial_and_cut": TrialAndCut}


# ---------------------------------------------------------------- the regime reader
# Chooser rule on the three estimates (memory m, hit rate h, signal reliability q), fitted on tuning seeds
# 10000..10199 at planner budget 700 by scripts/season_reader_fit.py (decile grids, exhaustive over the
# styles of the three leaves):
#     if h >= t_hit and q >= t_sig: style A  elif m >= t_mem: style B  else: style C
READER_RULE = {"t_hit": 0.375, "t_sig": -0.3128, "t_mem": 0.625,
               "A": "early_bettor", "B": "relationship", "C": "squeezer"}
# same form, fitted the same way, on the TRUE regime (m = memory_strength / 2, h = hit_share,
# q = -signal_sigma); the fit left the signal threshold open
ORACLE_RULE = {"t_hit": 0.4057, "t_sig": -math.inf, "t_mem": 0.5412,
               "A": "early_bettor", "B": "relationship", "C": "squeezer"}


def choose_style(est: dict, rule: dict) -> str:
    if est["hit"] >= rule["t_hit"] and est["signal"] >= rule["t_sig"]:
        return rule["A"]
    return rule["B"] if est["memory"] >= rule["t_mem"] else rule["C"]


def regime_reader_pick(history: dict) -> str:
    return choose_style(history_estimates(history), READER_RULE)


def regime_oracle_pick(sc) -> str:
    return choose_style({"memory": sc.memory_strength / REGIME_MEMORY[1], "hit": sc.hit_share,
                         "signal": -sc.signal_sigma}, ORACLE_RULE)


def make_reader(kind: str):
    """kind: 'own' reads this scenario's public history; 'shuffled' reads the history of scenario
    seed + 1 (wrong history, same kind of information); 'oracle' reads the true regime (not a legal
    player: an upper bound on what the clues could give)."""
    def player(ep: SeasonEpisode) -> SeasonEpisode:
        if kind == "own":
            style = regime_reader_pick(ep.history())
        elif kind == "shuffled":
            style = regime_reader_pick(generate(ep.s.seed + 1).history)
        else:
            style = regime_oracle_pick(ep.s)
        return make_player(style)(ep)
    player.__name__ = {"own": "regime_reader", "shuffled": "regime_reader_shuffled",
                       "oracle": "regime_oracle_chooser"}[kind]
    return player


def make_player(style: str, shuffle: bool = False, naive: bool = False):
    cls = STYLES[style]

    def player(ep: SeasonEpisode) -> SeasonEpisode:
        s = cls()
        s.shuffle, s.naive = shuffle, naive
        return s.play(ep)
    player.__name__ = style + ("_shuffled" if shuffle else "") + ("_naive" if naive else "")
    return player


STRATEGY_PLAYERS = {name: make_player(name) for name in STYLES}
