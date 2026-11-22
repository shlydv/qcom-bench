"""Reference planner and score for the season.

The reference planner is a near-perfect-information player: it reads every hidden number (appeals,
trends, each brand's forecast, room and allowance, the true mean demand of whatever set is listed) EXCEPT
the pre-drawn demand noise, and plays the real engine through the public API. It is a strong plan, not a
proven optimum. What it does:

  * Plan = an assortment per cycle, a message count per (review, brand), and one "take" level per
    review (the share of the brand's allowance it asks for). A plan is executed on the real engine
    and scored by the season's profit; the planner improves the plan by randomised first-improvement
    hill climbing over whole-season replays (the engine runs in about a millisecond).
  * Terms: with m messages the planner knows the brand's allowance after its m-th engaged round
    (warm brands count the first round double). It sends m - 1 messages that are engaged but not
    accepted (an `ask volume`, then proposals just above the allowance), and the last one exactly at
    the allowance, so the brand accepts it. The terms are the best mix of wholesale cut, revenue
    share and fee for the cycle's demand: wholesale price and revenue share are worth
    demand / forecast per dollar of the brand's concession, the fee its earned share. Unsold credit
    is always 0.
  * Orders each period come from a newsvendor rule on the true MEAN demand (`newsvendor_orders`), so
    unlike the old reference it risks stock-outs and leftovers like any player. The plan search is run
    under this rule. The old reference, which orders exactly the realised demand (it knows the dice),
    stays available as `orders="dice"` / `planner_hindsight_profit` for comparison; it scores about
    0.05 higher than this one.
  * Assortment moves: add, drop, swap one product in one cycle, evaluated by full replay, so the
    memory rules (reopened renewals, goodwill, leverage, drift, dropping costs) are priced in.

What it does not optimise: unsold credit and forward buying (never used), ordering ahead or above the
rule to earn a listing fee when demand is below 30% of the brand's forecast, proposals that are
not at the allowance (e.g. a different path through the counters), using different messages on the
same brand to shape goodwill beyond the take level, simultaneous changes to several cycles that
only pay together, the message pool beyond a local optimum, and anything beyond 6 messages per
brand per review. Local search can miss; some scripted players beat it on a few seeds (the score is
clipped to [-1, 1.5] for that reason).
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from functools import lru_cache
from statistics import NormalDist

from ..economics import EPS
from .brand import STerms, along
from .env import SeasonEpisode
from . import scenario as _sc
from .scenario import CYCLE, FEE_EARN_SHARE, K_REVIEW, SLOTS, SeasonScenario

TAKES = (1.0, 0.9, 0.8, 0.65, 0.5, 0.3)
SCORE_CLIP = (-1.0, 1.5)
DEFAULT_BUDGET = 2500         # whole-season replays per planned season (at most)
KICKS = 12                    # perturbation restarts of the local search
_ND = NormalDist()


# ---------------------------------------------------------------- terms
def _mix(tk, D: float, budget: float) -> STerms:
    """Best terms (b = 0) with perceived concession at most `budget` for a cycle with D units."""
    pr, Qc = tk.prod, tk.Qc
    w0 = pr.w0
    dw_max = max(0.0, w0 - pr.w_floor)
    F_max = min(pr.F_cap, pr.F_max_public)
    v_w = D / Qc if Qc > 0 else 0.0
    v_F = min(1.0, D / (FEE_EARN_SHARE * Qc)) if Qc > 0 else 0.0
    left = max(0.0, budget)
    cut = rs = F = 0.0
    order = ("F", "w", "r") if v_F > v_w else ("w", "r", "F")
    for f in order:
        if f == "w":
            x = min(dw_max, left / Qc)
            cut, left = x, left - x * Qc
        elif f == "r":
            x = min(pr.r_cap, left / (Qc * pr.p))
            rs, left = x, left - x * Qc * pr.p
        else:
            x = min(F_max, left)
            F, left = x, left - x
    w = math.ceil((w0 - cut) * 100 - 1e-7) / 100          # rounding in the brand's favour
    r = math.floor(rs * 1000 + 1e-7) / 1000
    F = float(math.floor(F + 1e-7))
    x = STerms(w, F, r, 0.0)
    over = tk.conc(x) - budget
    if over > 0 and F > 0:
        x = STerms(w, float(max(0.0, F - math.ceil(over))), r, 0.0)
    else:  # rounding slack back into the fee, up to its cap
        slack = budget - tk.conc(x)
        if slack >= 1.0:
            x = STerms(w, float(min(F_max, F + math.floor(slack + 1e-7))), r, 0.0)
    return x


def _propose(x: STerms) -> dict:
    return {"action": "propose", "wholesale_price": x.w, "listing_fee": x.F, "revenue_share": x.r,
            "unsold_credit": x.b}


def negotiate(ep: SeasonEpisode, pid: str, m: int, D: float, take: float = 1.0) -> None:
    """Spend up to m messages on pid and end with its deal (or the standing offer for m = 0)."""
    tk = ep.talks[pid]
    if tk.done:
        return
    m = min(m, K_REVIEW, ep.pool_left)
    if m <= 0:
        ep.step_action(pid, {"action": "accept"})
        return
    pr = tk.prod
    caps = STerms(pr.w_floor, min(pr.F_cap, pr.F_max_public), pr.r_cap, 0.0)
    C_caps = (tk.Qc * (pr.w0 - caps.w) + tk.Qc * caps.r * pr.p + caps.F)
    n = tk.n
    first = True
    for k in range(1, m + 1):
        if tk.done:
            return
        if k < m and first and not tk.asked_volume:
            ep.step_action(pid, {"action": "ask", "topic": "volume"})
            n = tk.n
            first = False
            continue
        step = 2 if (tk.G >= 0.3 and n == 0) else 1
        n_k = min(K_REVIEW, n + step)
        T = tk.C0 + take * (tk.allowance(n_k) - tk.C0)
        final = k == m or C_caps <= T + EPS
        if final:
            budget = min(T, C_caps)
            res = ep.step_action(pid, _propose(_mix(tk, D, budget)))
            if not tk.done:
                ep.step_action(pid, {"action": "accept"})
            return
        cap_room = min(C_caps, 0.98 * tk.ballpark_limit)
        budget = T + 0.5 * max(0.0, cap_room - T) + 1.0
        x = _mix(tk, D, min(budget, cap_room))
        res = ep.step_action(pid, _propose(x))
        if res.info.get("kind") == "error":
            break
        n = tk.n
        first = False
    if not tk.done:
        ep.step_action(pid, {"action": "accept"})


# ---------------------------------------------------------------- plans
@dataclass
class Plan:
    assort: list            # 3 lists of pids
    msgs: dict              # (review, pid) -> messages
    take: list              # 3 floats

    def key(self):
        return (tuple(tuple(sorted(a)) for a in self.assort),
                tuple(sorted((k, v) for k, v in self.msgs.items() if v > 0)), tuple(self.take))

    def copy(self) -> "Plan":
        return Plan([list(a) for a in self.assort], dict(self.msgs), list(self.take))

    def pool(self) -> int:
        return sum(v for (j, p), v in self.msgs.items() if p in self.assort[j - 1])


def newsvendor_orders(ep: SeasonEpisode, next_listed=None) -> dict:
    """Orders from the true MEAN demand of the listed set (the pre-drawn demand noise stays unknown).

    For each listed product i this period (t), with stock s on hand, contract (w, r, b) in force, price p:
      underage  cu = p (1 + r) - w                      (margin lost on a unit of demand not served)
      overage   co = h w + (1 - pi) w (1 - b)(1 - L)    h = HOLDING_RATE, L = LIQUIDATION; pi = chance the
                                                         leftover unit is used by the next period's demand
                                                         (pi = 0 when the listing ends after this period)
      critical ratio cr = cu / (cu + co), clipped to [0.001, 0.999]
      demand ~ mean_i(t) x exp(sigma z - sigma^2 / 2), sigma = DEMAND_SIGMA (the scenario's noise law)
      order = max(0, round(mean_i(t) exp(sigma z_cr - sigma^2 / 2) - s)), capped at the order cap.
    pi = P(this + next period's demand > the stock position) (the marginal leftover unit is used by the next
    period), found by fixed-point passes (3). The listing
    continues after period t when t is not the last period of its cycle, or (cycle end) when it is in
    `next_listed` (the next cycle's assortment, if the caller knows it; None means "the current set
    continues" before period 6). Period 6 always ends the listing."""
    sc, t = ep.s, ep.t
    listed = list(ep.listed)
    if not listed:
        return {}
    mean = sc.mean_demand(listed, t)
    stock = ep.stock()
    cycle_end = t % CYCLE == 0
    if t >= _sc.PERIODS:
        nxt = {}
    elif not cycle_end or next_listed is None:
        nxt = sc.mean_demand(listed, t + 1)
    else:
        nxt = sc.mean_demand(list(next_listed), t + 1) if next_listed else {}
    nd = _ND
    sig = _sc.DEMAND_SIGMA
    out = {}
    for pid in listed:
        c, pr = ep.listed[pid], sc.product(pid)
        w, r, b = c.terms.w, c.terms.r, c.terms.b
        cu = pr.p * (1.0 + r) - w
        m, s0 = mean[pid], float(stock.get(pid, 0))
        if cu <= 0 or m <= 0:
            out[pid] = 0
            continue
        loss_end = w * (1.0 - b) * (1.0 - _sc.LIQUIDATION)
        pi = 0.5 if pid in nxt else 0.0
        q = 0.0
        for _ in range(3):
            co = _sc.HOLDING_RATE * w + (1.0 - pi) * loss_end
            cr = min(0.999, max(0.001, cu / (cu + co)))
            pos = m * math.exp(sig * nd.inv_cdf(cr) - 0.5 * sig * sig)      # target stock position
            q = max(0.0, pos - s0)
            if pid not in nxt:
                break
            M = m + nxt[pid]                                               # this + next period demand
            sg = sig * math.sqrt(m * m + nxt[pid] ** 2) / M                # noise of the sum (independent)
            z = (math.log(max(1e-9, (s0 + q) / M)) + 0.5 * sg * sg) / sg
            pi = 1.0 - nd.cdf(z)                       # P(D_t + D_t+1 > stock position): the marginal unit is used
        out[pid] = min(int(math.floor(q + 0.5)), ep.order_cap(pid))
    return out


def execute(sc: SeasonScenario, plan: Plan, orders: str = "mean", neg: str = "plan") -> SeasonEpisode:
    """Play a plan on the real engine. orders: "dice" (orders = realised demand, the old reference),
    "mean" (newsvendor on the true mean demand, no dice), "public" (the styles' shared ordering rule).
    neg: "plan" (the planner's allowance-aware negotiation) or "public" (the `squeeze` routine with the
    plan's message counts, told the true mean demand)."""
    from .strategies import make_orders, squeeze
    ep = SeasonEpisode(sc)
    while ep.phase != "done":
        if ep.phase == "review":
            j = ep.review
            want = list(plan.assort[j - 1])[:SLOTS]
            for pid in list(ep.renewal_offers()):
                if pid not in want:
                    ep.step_action(pid, {"action": "no_renew"})
            t0 = ep.t
            for pid in want:
                if neg == "public":
                    m = min(plan.msgs.get((j, pid), 0), ep.pool_left)
                    D = sum(sc.mean_demand(want, t0 + i)[pid] for i in range(CYCLE)) / CYCLE
                    squeeze(ep, pid, m, D)
                else:
                    D = sum(sc.realised_demand(want, t0 + i)[pid] for i in range(CYCLE))
                    negotiate(ep, pid, plan.msgs.get((j, pid), 0), float(D), plan.take[j - 1])
            ep.close_review()
        else:
            t = ep.t
            if orders == "mean":
                cyc = (t - 1) // CYCLE
                nxt = plan.assort[cyc + 1] if cyc + 1 < len(plan.assort) else []
                ep.place_orders(newsvendor_orders(ep, nxt))
            elif orders == "public":
                ep.place_orders(make_orders(ep))
            else:
                dem = sc.realised_demand(list(ep.listed), t) if ep.listed else {}
                ep.place_orders({pid: min(d, ep.order_cap(pid)) for pid, d in dem.items()})
    return ep


def _profit(sc, plan, cache, orders="mean") -> float:
    k = plan.key()
    v = cache.get(k)
    if v is None:
        v = cache[k] = execute(sc, plan, orders).profit()
    return v


def plan_season(sc: SeasonScenario, budget: int = DEFAULT_BUDGET, orders: str = "mean", fixed=None) -> tuple:
    """(best Plan, its profit). Deterministic: the search is seeded from the scenario seed.
    orders: the ordering rule the search plays under (see `execute`); `fixed`: three assortments held
    fixed (only messages and take levels are searched)."""
    rng = random.Random(f"planner:{sc.seed}" if orders == "dice" else f"planner:{orders}:{sc.seed}")
    cache: dict = {}
    pids = list(sc.product_ids)
    zero = sc.zero_point

    def ev(plan):
        return _profit(sc, plan, cache, orders)

    # initial assortment: greedy add by replay at list terms, the same set in every cycle
    S: list = []
    cur = zero
    while fixed is None and len(S) < SLOTS:
        best, bv = None, cur
        for pid in pids:
            if pid in S:
                continue
            v = ev(Plan([S + [pid]] * 3, {}, [1.0] * 3))
            if v > bv + 1e-9:
                best, bv = pid, v
        if best is None:
            break
        S.append(best)
        cur = bv
    plan = Plan([list(S) for _ in range(3)] if fixed is None else [list(a) for a in fixed], {}, [1.0] * 3)
    cur = ev(plan)

    # initial messages: greedy by gain per message
    while plan.pool() < _sc.MESSAGE_POOL:
        best, bg = None, 1e-9
        for j in (1, 2, 3):
            for pid in plan.assort[j - 1]:
                m0 = plan.msgs.get((j, pid), 0)
                for d in (1, 2, 3):
                    if m0 + d > K_REVIEW or plan.pool() + d > _sc.MESSAGE_POOL:
                        continue
                    q = plan.copy()
                    q.msgs[(j, pid)] = m0 + d
                    g = (ev(q) - cur) / d
                    if g > bg:
                        best, bg = q, g
        if best is None:
            break
        plan, cur = best, ev(best)
    cur = ev(plan)

    def neighbours(pl):
        out = []
        for c in (1, 2, 3):
            a = pl.assort[c - 1]
            for pid in (pids if fixed is None else ()):
                if pid in a:
                    q = pl.copy()
                    q.assort[c - 1] = [x for x in a if x != pid]
                    out.append(q)
                    for new in pids:
                        if new not in a:
                            q = pl.copy()
                            q.assort[c - 1] = [new if x == pid else x for x in a]
                            q.msgs[(c, new)] = pl.msgs.get((c, pid), 0)
                            out.append(q)
                elif len(a) < SLOTS:
                    for m in (0, 3):
                        q = pl.copy()
                        q.assort[c - 1] = a + [pid]
                        q.msgs[(c, pid)] = m if pl.pool() + m <= _sc.MESSAGE_POOL else 0
                        out.append(q)
        slots = [(j, pid) for j in (1, 2, 3) for pid in pl.assort[j - 1]]
        for (j, pid) in slots:
            m0 = pl.msgs.get((j, pid), 0)
            for d in (-2, -1, 1, 2):
                m = m0 + d
                if 0 <= m <= K_REVIEW and pl.pool() + d <= _sc.MESSAGE_POOL:
                    q = pl.copy()
                    q.msgs[(j, pid)] = m
                    out.append(q)
        for _ in range(25):
            if len(slots) < 2:
                break
            a, b = rng.sample(slots, 2)
            if pl.msgs.get(a, 0) > 0 and pl.msgs.get(b, 0) < K_REVIEW:
                q = pl.copy()
                q.msgs[a] -= 1
                q.msgs[b] = q.msgs.get(b, 0) + 1
                out.append(q)
        for j in (1, 2, 3):
            for tk in TAKES:
                if tk != pl.take[j - 1]:
                    q = pl.copy()
                    q.take[j - 1] = tk
                    out.append(q)
        rng.shuffle(out)
        return out

    def climb(plan, cur, limit):
        improved = True
        while improved and len(cache) < limit:
            improved = False
            for q in neighbours(plan):
                if len(cache) >= limit:
                    break
                v = ev(q)
                if v > cur + 1e-6:
                    plan, cur, improved = q, v, True
                    break
        return plan, cur

    def realloc(plan, cur, limit):
        """Separable knapsack: profit of each (review, brand) at 0..6 messages with the rest fixed,
        then the best split of the pool by dynamic programming. Returns the plan if it is better."""
        slots = [(j, pid) for j in (1, 2, 3) for pid in plan.assort[j - 1]]
        table = []
        for sl in slots:
            row = []
            for m in range(K_REVIEW + 1):
                if len(cache) >= limit:
                    return plan, cur
                q = plan.copy()
                q.msgs[sl] = m
                row.append(ev(q))
            table.append(row)
        best = {0: (0.0, [])}   # messages used -> (sum of gains over m = 0, choice list)
        for row in table:
            nxt = {}
            for used, (val, ch) in best.items():
                for m, v in enumerate(row):
                    u = used + m
                    if u > _sc.MESSAGE_POOL:
                        break
                    cand = val + (v - row[0])
                    if u not in nxt or cand > nxt[u][0]:
                        nxt[u] = (cand, ch + [m])
            best = nxt
        val, ch = max(best.values(), key=lambda x: x[0])
        q = plan.copy()
        for sl, m in zip(slots, ch):
            q.msgs[sl] = m
        v = ev(q)
        return (q, v) if v > cur + 1e-6 else (plan, cur)

    def climb_all(plan, cur, limit):
        while True:
            plan, cur = climb(plan, cur, limit)
            before = cur
            plan, cur = realloc(plan, cur, limit)
            if cur <= before + 1e-6 or len(cache) >= limit:
                return plan, cur

    plan, cur = climb_all(plan, cur, budget)
    # iterated local search: kick the best plan with a few random moves, climb again, keep if better
    kicks = 0
    while len(cache) < budget and kicks < KICKS:
        kicks += 1
        q = plan
        for _ in range(rng.choice((2, 3, 4))):
            q = rng.choice(neighbours(q)[:60])
        v = ev(q)
        q, v = climb_all(q, v, min(budget, len(cache) + 500))
        if v > cur + 1e-6:
            plan, cur = q, v
    if cur < zero and fixed is None:   # never worse than doing nothing
        plan, cur = Plan([[], [], []], {}, [1.0] * 3), zero
    return plan, cur


@lru_cache(maxsize=4096)
def planner_profit(sc: SeasonScenario) -> float:
    """The score's reference: the planner that knows every hidden number except the realised demand noise."""
    return plan_season(sc)[1]


@lru_cache(maxsize=4096)
def planner_hindsight_profit(sc: SeasonScenario) -> float:
    """The old reference, kept for comparison: it also orders exactly the realised demand (the dice)."""
    return plan_season(sc, orders="dice")[1]


def score_of(profit: float, zero: float, planner: float) -> float:
    den = planner - zero
    if den <= 1.0:
        return 0.0
    return min(SCORE_CLIP[1], max(SCORE_CLIP[0], (profit - zero) / den))
