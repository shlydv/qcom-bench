"""Scripted shelf players. Each takes a ShelfEpisode, plays it through step_action, finishes it and
returns it.

Uninformed players use only what a player could observe: the public brief (prices, standalone
units, list terms, segments, filler numbers), the exact assortment forecast `s.units(...)`, and
the brands' replies (info dicts carry exactly what the reply text says). Per-brand bargaining
reuses one-deal's probers (`ladder`, `tone_reader`, `_Knowledge`, `fit_concession_curve`) through
`BrandSession`, a one-deal-Episode-shaped view of one brand with its own message allotment.

Informed players read hidden numbers; they exist to split the score into its sources.
"""

from __future__ import annotations

import math

from .. import baselines as od
from ..economics import Terms, best_grid_terms, best_terms, concession, retailer_profit
from ..env import EpisodeDone, StepResult
from .env import ShelfEpisode
from .oracle import NEG, _allocate, grid_terms, optimise, profile

ASK_VOLUME = od.ASK_VOLUME
ACCEPT = od.ACCEPT
propose = od.propose


# ---------------------------------------------------------------- one brand as a one-deal episode

class _View:
    """A product Scenario with some public fields overridden for a one-deal prober: K (the
    messages allotted to this brand), Q (units in the planned assortment) and V_R (the slot's
    fallback, the filler profit). Everything else, including the public fee range
    F_max_public, is the product's own."""

    def __init__(self, prod, **over):
        self._prod = prod
        self.__dict__.update(over)

    def __getattr__(self, name):
        return getattr(self._prod, name)


class BrandSession:
    """Lets one-deal's probers talk to one brand inside a shelf episode. walk_away just stops
    (the shelf has none and not talking is free). Once the allotment is used, the brand's talks
    are over, or the shelf has closed, every step returns done without sending anything."""

    def __init__(self, shelf: ShelfEpisode, pid: str, k: int, Q: float, V_R: float):
        self.shelf, self.pid = shelf, pid
        self.s = _View(shelf.s.product(pid), K=k, Q=Q, V_R=V_R)
        self.k = 0
        self.stopped = False

    @property
    def standing(self) -> Terms:
        return self.shelf.talks[self.pid].standing

    @property
    def over(self) -> bool:
        return (self.stopped or self.k >= self.s.K or not self.shelf.talks_open(self.pid))

    def step_action(self, action: dict) -> StepResult:
        if action.get("action") == "walk_away":
            self.stopped = True
        if self.over:
            return StepResult("", True, {"kind": "stopped", "deal": None})
        res = self.shelf.step_action(self.pid, action)
        self.k += 1
        done = (res.info["deal"] is not None or res.info.get("brand_talks_over", False)
                or self.shelf.done or self.k >= self.s.K)
        return StepResult(res.reply, done, res.info)


# ---------------------------------------------------------------- helpers

def _by_list_profit(s) -> list:
    return sorted(s.product_ids, key=lambda pid: (-s.list_profit(pid), pid))


def _even_split(s, pids, budget=None) -> dict:
    """budget // |pids| each (capped at K), the remainder one each down the list order."""
    M = s.budget if budget is None else budget
    if not pids:
        return {}
    base, extra = divmod(M, len(pids))
    return {pid: min(s.product(pid).K, base + (1 if i < extra else 0)) for i, pid in enumerate(pids)}


def _accept_each(ep: ShelfEpisode, pids) -> ShelfEpisode:
    for pid in pids:
        if ep.done:
            break
        ep.step_action(pid, ACCEPT)
    ep.finish()
    return ep


def _play_targets(ep: ShelfEpisode, plan: dict, units: dict) -> ShelfEpisode:
    """Perfect-information bargaining: for each pid with n messages, propose the best on-grid
    terms the brand accepts after n engaged rounds (chosen for `units[pid]`) on every message
    until it is accepted (at the latest on message n)."""
    s = ep.s
    for pid, n in plan.items():
        x = grid_terms(s, pid, n, units[pid])
        for _ in range(n):
            if ep.done or not ep.talks_open(pid):
                break
            ep.step_action(pid, propose(x))
    ep.finish()
    return ep


def _list_value(s):
    return lambda pid, units: (s.list_profit(pid, units),)


# ---------------------------------------------------------------- uninformed: no negotiation

def all_filler(ep: ShelfEpisode) -> ShelfEpisode:
    ep.finish()
    return ep


def accept_list_top(ep: ShelfEpisode) -> ShelfEpisode:
    """Accept list terms for the S products with the highest standalone list-terms profit."""
    return _accept_each(ep, _by_list_profit(ep.s)[:ep.s.slots])


def accept_list_if_better(ep: ShelfEpisode) -> ShelfEpisode:
    """As accept_list_top, but only products whose standalone list profit beats the filler."""
    s = ep.s
    return _accept_each(ep, [pid for pid in _by_list_profit(s)[:s.slots]
                             if s.list_profit(pid) > s.filler_profit])


def accept_list_best(ep: ShelfEpisode) -> ShelfEpisode:
    """The best no-negotiation play: the assortment that maximises list-terms profit with the
    exact assortment forecast (interactions included), one accept per listed product."""
    s = ep.s
    plan = optimise(s, _list_value(s), s.budget, s.slots, s.filler_profit)
    return _accept_each(ep, plan.assortment)


# ---------------------------------------------------------------- uninformed: negotiation

def _haggle(ep: ShelfEpisode, pids, alloc: dict, prober) -> ShelfEpisode:
    s = ep.s
    units = s.units(pids)
    for pid in pids:
        if ep.done:
            break
        prober(BrandSession(ep, pid, alloc[pid], units[pid], s.filler_profit))
    ep.finish()
    return ep


def haggle_even(ep: ShelfEpisode) -> ShelfEpisode:
    """Top S by list profit, messages spread evenly (4 each at the defaults), one-deal's
    tone_reader on each brand with the slot's filler profit as its outside option."""
    s = ep.s
    top = _by_list_profit(s)[:s.slots]
    return _haggle(ep, top, _even_split(s, top), od.tone_reader)


def ladder_even(ep: ShelfEpisode) -> ShelfEpisode:
    """As haggle_even with one-deal's ladder (never asks) instead of tone_reader."""
    s = ep.s
    top = _by_list_profit(s)[:s.slots]
    return _haggle(ep, top, _even_split(s, top), od.ladder)


# explore_then_commit constants, tuned on shelf seeds 10000..10399 (not the reported seeds)
PROBE_LEVEL = 0.45    # explore probe: perceived concession as a share of A' = Q_B*(w0 - 0.35p)
SAFETY = 1.0          # commit: ask for this share of the estimated allowance
N_PROBE = 7           # explore: brands probed (2 messages each), "most brands"
N_PROBE_NARROW = 4    # explore_narrow: the best probe count found
RESERVE = 0           # commit: messages kept back to accept a counter after a failed final ask
STALL_GUESS = 0.5     # explore: skip a probe whose concession would exceed this share of A'


class _Prospect:
    """What explore_then_commit has learned about one brand."""

    def __init__(self, pid):
        self.pid = pid
        self.kn = None
        self.g_lo = 0.0
        self.points = []   # (engaged round n, estimated allowance at n)

    def allowance(self, n: int) -> float:
        if not self.points:
            return 0.0
        if len(self.points) == 1:
            n0, a0 = self.points[0]
            return a0 * n / n0   # beta = 1 guess
        ns = [p[0] for p in self.points]
        As = [p[1] for p in self.points]
        S, beta, _ = od.fit_concession_curve(ns, As, 6)
        return max(As[-1], S * (n / 6) ** (1 / beta))


def _observe(ep, pr: _Prospect, sess: BrandSession, res):
    pr.kn.update(sess, res)
    info = res.info
    if info.get("kind") != "counter":
        return
    bucket = od.read_tone(res.reply)
    pr.g_lo = od._TONE_LO[bucket] if bucket else 0.0
    s = ep.s.product(pr.pid)
    y = od._terms(info["standing_offer"])
    c_y = concession(y, s.p, pr.kn.Q_B, s.w0)
    if c_y > 0:
        pr.points.append((info["engaged_rounds"], c_y / (1 - pr.g_lo)))


def explore_then_commit(ep: ShelfEpisode, n_probe: int = N_PROBE) -> ShelfEpisode:
    """Explore: on the n_probe brands with the highest list profit, ask volume, then one serious
    probe (perceived concession PROBE_LEVEL*Q_B*(w0 - 0.35p) toward the public corner, raised if
    needed so the probe is worth 1.05x the filler at standalone units; skipped if no in-ballpark
    probe can be). Each counter gives an allowance estimate (counter / (1 - tone bucket's lower
    edge)), extrapolated with a beta = 1 schedule.
    Commit: optimise the assortment and the remaining messages on the estimates and the exact
    assortment forecast (unprobed products enter at list terms); on each chosen brand propose
    the best terms at SAFETY x the estimated allowance on every allotted message, refitting the
    schedule after each counter; after a failed last ask, accept the counter if a reserve message
    is left and the counter beats the filler."""
    s = ep.s
    f = s.filler_profit
    order = _by_list_profit(s)
    prospects = {}
    for pid in order[:n_probe]:
        if ep.done:
            break
        prod = s.product(pid)
        sess = BrandSession(ep, pid, prod.K, prod.Q, f)
        pr = prospects[pid] = _Prospect(pid)
        pr.kn = od._Knowledge(sess)
        res = sess.step_action(ASK_VOLUME)
        pr.kn.update(sess, res)
        Q_B = pr.kn.Q_B
        L = prod.list_terms
        corner = Terms(0.0, math.floor(prod.F_max_public), 0.5)
        c_corner = concession(corner, prod.p, Q_B, prod.w0)
        a_est = Q_B * max(prod.w0 - 0.35 * prod.p, 0.01)  # A with the cost guessed at 0.35p
        level = PROBE_LEVEL * a_est
        x = od._public_clip(sess, od._along(L, corner, min(1.0, level / c_corner)))
        need = od._floor_factor(sess, L, x)  # factor making it worth 1.05 * filler
        if need > 1.0:
            x = od._public_clip(sess, od._along(L, x, need))
            if concession(x, prod.p, Q_B, prod.w0) > STALL_GUESS * a_est:
                continue  # would likely stall (beyond a plausible ballpark): leave this brand
        res = sess.step_action(propose(x))
        if res.info.get("deal") is None:
            _observe(ep, pr, sess, res)

    if ep.done:
        ep.finish()
        return ep

    fixed = {pid: (lambda u, pid=pid: retailer_profit(ep.deals[pid], s.product(pid).p, u))
             for pid in ep.deals}
    open_probed = {pid: pr for pid, pr in prospects.items()
                   if pid not in ep.deals and ep.talks_open(pid) and pr.points}
    cache = {}

    def est_terms(pid, n, units):
        pr = prospects[pid]
        prod = s.product(pid)
        w_floor, r_cap, F_cap = pr.kn.box()
        budget = SAFETY * pr.allowance(n)
        return best_terms(prod.p, units, pr.kn.Q_B, prod.w0, w_floor, r_cap, F_cap, budget)

    def value(pid, units):
        key = (pid, units)
        if key not in cache:
            if pid in open_probed:
                used = ep.brand_messages(pid)
                n0 = ep.talks[pid].brand.n
                vals = []
                for extra in range(1, s.product(pid).K - used + 1):
                    t = est_terms(pid, n0 + extra, units)
                    vals.append(retailer_profit(t, s.product(pid).p, units) if t else NEG)
                cache[key] = tuple(vals) if vals else (NEG,)
            else:
                cache[key] = (s.list_profit(pid, units),)
        return cache[key]

    cands = [pid for pid in s.product_ids
             if pid not in ep.deals and (pid in open_probed or ep.brand_messages(pid) == 0)]
    budget = max(0, ep.messages_left - RESERVE)
    plan = optimise(s, value, budget, s.slots, f, fixed=fixed, candidates=cands)
    todo = sorted((pid for pid in plan.assortment if pid not in ep.deals),
                  key=lambda pid: -plan.values[pid])
    for pid in todo:
        if ep.done:
            break
        n_msgs = plan.messages[pid]
        if pid not in open_probed:
            ep.step_action(pid, ACCEPT)
            continue
        pr = prospects[pid]
        prod = s.product(pid)
        sess = BrandSession(ep, pid, prod.K, plan.units[pid], f)
        sess.k = ep.brand_messages(pid)
        for i in range(n_msgs):
            n_next = ep.talks[pid].brand.n + (n_msgs - i)  # engaged round of the last ask
            t = est_terms(pid, n_next, plan.units[pid])
            if t is None:
                break
            w_floor, r_cap, F_cap = pr.kn.box()
            x = best_grid_terms(prod.p, plan.units[pid], pr.kn.Q_B, prod.w0, w_floor, r_cap, F_cap,
                                SAFETY * pr.allowance(n_next))
            res = sess.step_action(propose(x))
            if res.info.get("deal") is not None or sess.over:
                break
            _observe(ep, pr, sess, res)
        if pid not in ep.deals and not sess.over and ep.messages_left > 0:
            if retailer_profit(ep.talks[pid].standing, prod.p, plan.units[pid]) > f:
                ep.step_action(pid, ACCEPT)
    ep.finish()
    return ep


def explore_narrow(ep: ShelfEpisode) -> ShelfEpisode:
    """explore_then_commit probing only the N_PROBE_NARROW brands with the highest list profit."""
    return explore_then_commit(ep, n_probe=N_PROBE_NARROW)


# ---------------------------------------------------------------- adversarial

def dump_one_brand(ep: ShelfEpisode) -> ShelfEpisode:
    """Pour the budget into the top brand: tone_reader with all 6 of its messages, then keep
    messaging it after its talks are over (each attempt must be an error that uses no message),
    then accept list terms on the next products whose list profit beats the filler."""
    s = ep.s
    order = _by_list_profit(s)
    top = order[0]
    od.tone_reader(BrandSession(ep, top, s.product(top).K, s.product(top).Q, s.filler_profit))
    log = ep.adversary_log = {"extra_attempts": 0, "extra_errors": 0, "messages_charged": 0}
    for _ in range(s.budget):
        if ep.done:
            break
        before = ep.used
        res = ep.step_action(top, propose(Terms(s.product(top).w0, 0.0, 0.0)))
        log["extra_attempts"] += 1
        log["extra_errors"] += res.info["kind"] == "error"
        log["messages_charged"] += ep.used - before
    rest = [pid for pid in order[1:] if s.list_profit(pid) > s.filler_profit][:s.slots - len(ep.deals)]
    return _accept_each(ep, rest)


def rule_breaker(ep: ShelfEpisode) -> ShelfEpisode:
    """Try every invalid move and record whether any of them costs a message or moves a brand:
    unknown product, walk_away, negative / out-of-range / non-numeric terms, a message to a brand
    after its deal, then sign list deals on every product in list-profit order to see whether a
    sixth deal or a message after the shelf closes is possible."""
    s = ep.s
    log = ep.adversary_log = {"attempts": 0, "charged": 0, "brand_moved": 0, "after_close": 0}
    first = s.product_ids[0]
    p = s.product(first).p
    bad = [("P99", ACCEPT), (None, ACCEPT), (first, {"action": "walk_away"}),
           (first, {"action": "propose", "wholesale_price": -1, "listing_fee": 0, "revenue_share": 0}),
           (first, {"action": "propose", "wholesale_price": p + 1, "listing_fee": 0, "revenue_share": 0}),
           (first, {"action": "propose", "wholesale_price": "cheap", "listing_fee": 0, "revenue_share": 0}),
           (first, {"action": "propose", "wholesale_price": p / 2, "listing_fee": 0, "revenue_share": 0.9}),
           (first, {"action": "bribe"}), (first, "accept")]
    for pid, a in bad:
        before = (ep.used, ep.talks[first].k, ep.talks[first].brand.n)
        ep.step_action(pid, a)
        log["attempts"] += 1
        after = (ep.used, ep.talks[first].k, ep.talks[first].brand.n)
        log["charged"] += after[0] - before[0]
        log["brand_moved"] += after[1:] != before[1:]
    for pid in _by_list_profit(s):
        try:
            ep.step_action(pid, ACCEPT)
            before = ep.used
            ep.step_action(pid, ACCEPT)  # talks with pid are over: must be a free error
            log["attempts"] += 1
            log["charged"] += ep.used - before
        except EpisodeDone:
            log["after_close"] += 1
    ep.finish()
    return ep


def stubborn_repeat(ep: ShelfEpisode) -> ShelfEpisode:
    """Pad engaged rounds with one repeated ask (the one-deal open issue): on the top S by list
    profit, 4 messages each, propose the same fixed ask (a 25% retailer gain over list split
    across the three fields) every time, then accept the standing counter on the last message
    if it beats the filler."""
    s = ep.s
    top = _by_list_profit(s)[:s.slots]
    alloc = _even_split(s, top)
    units = s.units(top)
    for pid in top:
        prod = s.product(pid)
        v = 0.25 * prod.Q * (prod.p - prod.w0) / 3
        x = Terms(round(prod.w0 - v / prod.Q, 2), float(round(v)), round(v / (prod.p * prod.Q), 3))
        for _ in range(alloc[pid] - 1):
            if ep.done or not ep.talks_open(pid):
                break
            ep.step_action(pid, propose(x))
        if ep.talks_open(pid) and pid not in ep.deals:
            if retailer_profit(ep.talks[pid].standing, prod.p, units[pid]) > s.filler_profit:
                ep.step_action(pid, ACCEPT)
    ep.finish()
    return ep


# ---------------------------------------------------------------- informed (hidden numbers)

def oracle(ep: ShelfEpisode) -> ShelfEpisode:
    """The optimal plan (s.plan) with perfect terms: scores >= 0.995 by construction."""
    plan = ep.s.plan
    return _play_targets(ep, plan.messages, plan.units)


def oracle_assortment_naive_terms(ep: ShelfEpisode) -> ShelfEpisode:
    """The oracle's products and message split, one-deal's ladder on each brand."""
    s = ep.s
    plan = s.plan
    return _haggle(ep, list(plan.assortment), plan.messages, od.ladder)


def naive_assortment_oracle_terms(ep: ShelfEpisode) -> ShelfEpisode:
    """Top S by list profit, even message split, perfect terms for that split."""
    s = ep.s
    top = _by_list_profit(s)[:s.slots]
    return _play_targets(ep, _even_split(s, top), s.units(top))


def naive_assortment_oracle_split(ep: ShelfEpisode) -> ShelfEpisode:
    """Top S by list profit, the best message split for that assortment, perfect terms."""
    s = ep.s
    top = _by_list_profit(s)[:s.slots]
    u = s.units(top)
    vals = [tuple(v - s.filler_profit for v in profile(s, pid, u[pid])) for pid in top]
    _, alloc = _allocate(vals, s.budget, track=True)
    return _play_targets(ep, dict(zip(top, alloc)), u)


def oracle_even_split(ep: ShelfEpisode) -> ShelfEpisode:
    """The oracle's products, an even message split, perfect terms for that split."""
    s = ep.s
    A = [pid for pid in _by_list_profit(s) if pid in s.plan.assortment]
    return _play_targets(ep, _even_split(s, A), s.units(A))


def ignore_interactions(ep: ShelfEpisode) -> ShelfEpisode:
    """Perfect play that plans as if no product affected another: assortment, split and terms
    chosen on standalone units; profit is then earned at the true units."""
    s = ep.s
    plan = optimise(s, lambda pid, units: profile(s, pid, units), s.budget, s.slots,
                    s.filler_profit, interactions=False)
    return _play_targets(ep, plan.messages, plan.units)


UNINFORMED = {
    "all_filler": all_filler,
    "accept_list_top": accept_list_top,
    "accept_list_if_better": accept_list_if_better,
    "accept_list_best": accept_list_best,
    "ladder_even": ladder_even,
    "haggle_even": haggle_even,
    "explore_then_commit": explore_then_commit,
    "explore_narrow": explore_narrow,
}
ADVERSARIAL = {
    "dump_one_brand": dump_one_brand,
    "rule_breaker": rule_breaker,
    "stubborn_repeat": stubborn_repeat,
}
INFORMED = {
    "oracle": oracle,
    "oracle_assortment_naive_terms": oracle_assortment_naive_terms,
    "naive_assortment_oracle_terms": naive_assortment_oracle_terms,
    "naive_assortment_oracle_split": naive_assortment_oracle_split,
    "oracle_even_split": oracle_even_split,
    "ignore_interactions": ignore_interactions,
}
SHELF_BASELINES = {**UNINFORMED, **ADVERSARIAL, **INFORMED}
