"""SeasonEpisode: the action-level phase machine of the season.

  review (before periods 1, 3, 5)  step_action(pid, action) ... close_review()
  orders (every period)            place_orders({pid: qty})  -> the period resolves
  done                             after period 6 resolves and the final stock is settled

Invalid actions (wrong phase, unknown product, bad arguments, talks over, pool spent, slots full)
change nothing, use no message, and are returned as an error result; nothing raises.
"""

from __future__ import annotations

import copy
import json
import math
from dataclasses import dataclass
from typing import Optional, Union

from ..env import StepResult
from .brand import (GW_DROP, GW_RETURNS, GW_RETURNS_ALARM, GW_SQUEEZED, GW_STEP, GW_SURPLUS_GOOD,
                    FORECAST_LEARN, UNLISTED_DRIFT, UNLISTED_DRIFT_MAX, UNLISTED_TREND, LIMIT_KEYS,
                    BrandMemory, ReviewTalks, STerms, leverage, terms_line)
from .scenario import (CYCLE, FEE_EARN_SHARE, HOLDING_RATE, K_REVIEW, LIQUIDATION, MESSAGE_POOL, PERIODS, PRESEASON,
                       REVIEW_PERIODS, SLOTS, SeasonScenario, generate)

ACTIONS = ("propose", "ask", "accept", "no_renew")
MESSAGE_ACTIONS = ("propose", "ask")


class SeasonActionError(ValueError):
    pass


def _num(obj: dict, key: str, default=None) -> float:
    if key not in obj:
        if default is not None:
            return default
        raise SeasonActionError(f"missing field {key!r}")
    v = obj[key]
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise SeasonActionError(f"{key!r} must be a number")
    v = float(v)
    if math.isnan(v) or math.isinf(v):
        raise SeasonActionError(f"{key!r} must be finite")
    if v < 0:
        raise SeasonActionError(f"{key!r} must not be negative")
    return v


def validate_action(obj, p: float, F_max: float) -> dict:
    """Normalise a review action. Ranges are the public ones. unsold_credit defaults to 0."""
    if not isinstance(obj, dict):
        raise SeasonActionError("action must be an object")
    act = obj.get("action")
    if not isinstance(act, str) or act not in ACTIONS:
        raise SeasonActionError(f"unknown action {act!r}; use one of {', '.join(ACTIONS)}")
    if act == "propose":
        w, F, r = _num(obj, "wholesale_price"), _num(obj, "listing_fee"), _num(obj, "revenue_share")
        b = _num(obj, "unsold_credit", 0.0)
        if w > p + 1e-9:
            raise SeasonActionError(f"wholesale_price must be between 0 and {p:.2f}")
        if F > F_max + 1e-9:
            raise SeasonActionError(f"listing_fee must be between 0 and {F_max:,.0f}")
        if r > 0.5 + 1e-12:
            raise SeasonActionError("revenue_share must be between 0 and 0.5")
        if b > 1.0 + 1e-12:
            raise SeasonActionError("unsold_credit must be between 0 and 1")
        return {"action": "propose", "wholesale_price": w, "listing_fee": F, "revenue_share": r,
                "unsold_credit": b}
    if act == "ask":
        topic = obj.get("topic")
        if not isinstance(topic, str):
            raise SeasonActionError("ask needs a string 'topic'")
        return {"action": "ask", "topic": topic}
    return {"action": act}


@dataclass
class Contract:
    cid: int
    pid: str
    review: int
    start: int                 # first period of the cycle
    terms: STerms
    renewal: bool              # signed from a renewal offer's talks
    Qc: float                  # brand's cycle forecast at signing
    lam: float
    S: float
    C: float                   # brand's perceived concession of the terms
    surplus_share: float       # 1 - C/S
    messages: int
    engaged_rounds: int
    ordered: int = 0
    sold: int = 0
    credited_units: int = 0
    credit_paid: float = 0.0
    fee_refund: float = 0.0    # unearned part of the fee, returned to the brand at cycle end

    def fee_earned_share(self) -> float:
        need = FEE_EARN_SHARE * self.Qc
        return 1.0 if need <= 0 else min(1.0, self.ordered / need)

    def as_dict(self, c: float, p: float) -> dict:
        x = self.terms
        brand_profit = (self.ordered * (x.w - c) - (x.F - self.fee_refund) - x.r * p * self.sold
                        - self.credit_paid)
        return {"pid": self.pid, "review": self.review, "periods": [self.start, self.start + CYCLE - 1],
                "terms": x.as_dict(), "renewal_talks": self.renewal, "brand_cycle_forecast": self.Qc,
                "brand_concession": self.C, "brand_surplus_share": self.surplus_share,
                "messages": self.messages, "engaged_rounds": self.engaged_rounds,
                "ordered": self.ordered, "sold": self.sold, "credited_units": self.credited_units,
                "credit_paid": self.credit_paid, "fee_refund": self.fee_refund,
                "brand_profit_realised": brand_profit}


LEDGER_ITEMS = ("retail_revenue", "revenue_share", "wholesale_cost", "holding_cost", "listing_fee",
                "settlement_recovery", "filler")


class SeasonEpisode:
    def __init__(self, scenario: Union[int, SeasonScenario]):
        self.s = scenario if isinstance(scenario, SeasonScenario) else generate(scenario)
        s = self.s
        self.mem = {pid: BrandMemory(qb=s.product(pid).qb0, strength=s.memory_strength) for pid in s.product_ids}
        self.t = 1
        self.review = 0                   # 1, 2, 3 while in / after that review
        self.phase = "review"
        self.pool_used = 0
        self.messages_by_review = {i + 1: 0 for i in range(len(REVIEW_PERIODS))}
        self.listed: dict = {}            # pid -> Contract in force
        self.lots: dict = {pid: [] for pid in s.product_ids}   # FIFO [qty, w, b, cid]
        self.contracts: list = []         # every Contract signed, in order
        self.talks: dict = {}
        self.review_deals: dict = {}
        self.periods: list = []           # one record per resolved period
        self.ledger = {t: {pid: dict.fromkeys(LEDGER_ITEMS, 0.0) for pid in s.product_ids + ("filler",)}
                       for t in range(1, PERIODS + 1)}
        self.settlements: list = []
        self.errors = 0
        self.infos: list = []
        self.transcript: list = []
        self._open_review()

    # ------------------------------------------------------------ reviews
    def _open_review(self):
        s = self.s
        self.review = REVIEW_PERIODS.index(self.t) + 1
        j = self.review
        prev = self.listed
        for pid in s.product_ids:
            m, prod = self.mem[pid], s.product(pid)
            if j > 1:
                if pid in prev:
                    c = prev[pid]
                    dem = [rec["products"][pid]["demand"] for rec in self.periods[-CYCLE:]]
                    rate = sum(dem) / len(dem)
                    m.qb += FORECAST_LEARN * (rate - m.qb)
                    m.tough, m.flex = leverage(prod, rate, s.house_expected(prev)[pid])
                    m.drift = 0.0
                    if c.surplus_share >= GW_SURPLUS_GOOD:
                        m.bump(j, "generous_deal", GW_STEP)
                    elif c.surplus_share <= GW_SQUEEZED:
                        m.bump(j, "squeezed", -GW_STEP)
                else:
                    m.tough = m.flex = 0.0
                    if prod.trend > UNLISTED_TREND:
                        m.drift = min(UNLISTED_DRIFT_MAX, m.drift + UNLISTED_DRIFT)
                    elif prod.trend < -UNLISTED_TREND:
                        m.drift = max(-UNLISTED_DRIFT_MAX, m.drift - UNLISTED_DRIFT)
            m.listed_last_cycle = pid in prev
            m.goodwill_path.append((f"review {j}", m.G))
        self.talks = {pid: ReviewTalks(s.product(pid), self.mem[pid], j,
                                       renewal_prev=prev[pid].terms if pid in prev else None)
                      for pid in s.product_ids}
        self.review_deals = {}
        self.phase = "review"

    def renewal_offers(self) -> dict:
        """pid -> renewal offer (the standing offer it opened this review with)."""
        if self.phase != "review":
            return {}
        return {pid: tk.opening.as_dict() for pid, tk in self.talks.items() if tk.renewal}

    @property
    def pool_left(self) -> int:
        return MESSAGE_POOL - self.pool_used

    def step_action(self, pid, action) -> StepResult:
        err = self._check(pid, action)
        if isinstance(err, str):
            return self._error(pid, action, err)
        a = err
        tk = self.talks[pid]
        if a["action"] == "no_renew":
            tk.done, tk.outcome = True, "not_renewed"
            info = self._info(pid, "not_renewed", None)
            return self._record(pid, action, "Noted: no renewal this review.", info)
        d = tk.respond(a)
        if a["action"] in MESSAGE_ACTIONS:
            self.pool_used += 1
            self.messages_by_review[self.review] += 1
        if d.deal is not None:
            self.review_deals[pid] = Contract(
                cid=len(self.contracts) + len(self.review_deals), pid=pid, review=self.review, start=self.t,
                terms=d.deal, renewal=tk.renewal, Qc=tk.Qc, lam=tk.lam, S=tk.S, C=tk.conc(d.deal),
                surplus_share=tk.surplus_share(d.deal), messages=tk.k, engaged_rounds=tk.n)
        body = tk.reply(d)
        info = self._info(pid, d.kind, d)
        reply = f"{body}\n{terms_line(tk.standing)}\n{self.status_line(pid)}"
        return self._record(pid, action, reply, info)

    def _check(self, pid, action):
        if self.phase != "review":
            return f"no review is open (phase: {self.phase})"
        if not isinstance(pid, str) or pid not in self.talks:
            return f"unknown product {pid!r}; use one of {', '.join(self.s.product_ids)}"
        prod = self.s.product(pid)
        try:
            a = validate_action(action, prod.p, prod.F_max_public)
        except SeasonActionError as e:
            return str(e)
        tk = self.talks[pid]
        if tk.done:
            return f"talks with {pid} are over this review ({tk.outcome})"
        if a["action"] == "no_renew" and not tk.renewal:
            return f"{pid} has no renewal offer; to leave it out, do not sign it"
        if a["action"] in MESSAGE_ACTIONS and self.pool_left <= 0:
            return "the season's message pool is used up (accepting a standing offer is still free)"
        if a["action"] in ("propose", "accept") and len(self.review_deals) >= SLOTS:
            return f"all {SLOTS} slots are already signed for this cycle"
        return a

    def _info(self, pid, kind, d) -> dict:
        tk = self.talks[pid]
        info = {"pid": pid, "kind": kind, "review": self.review, "error": None,
                "engaged": bool(d and d.engaged), "engaged_rounds": tk.n,
                "standing_offer": tk.standing.as_dict(), "brand_messages_used": tk.k,
                "brand_messages_left": K_REVIEW - tk.k, "pool_used": self.pool_used,
                "pool_left": self.pool_left, "talks_over": tk.done, "outcome": tk.outcome,
                "deal": tk.deal.as_dict() if tk.deal is not None else None,
                "violated": {LIMIT_KEYS[f]: v for f, v in (d.violated if d else {}).items()},
                "limits_named": {LIMIT_KEYS[f]: v for f, v in tk.named.items()},
                "tone": tk.tone if kind == "counter" else None,
                "goodwill_cue": tk.goodwill if kind == "counter" else None,
                "brand_volume": int(round(tk.Qc)) if kind == "volume" else None,
                "renewal": tk.renewal, "deals_signed": len(self.review_deals)}
        if d is not None and d.proposal is not None:
            info["proposal"] = d.proposal.as_dict()
        if d is not None and d.repeated:
            info["repeated_limits"] = sorted(LIMIT_KEYS[f] for f in d.repeated)
        return info

    def _record(self, pid, action, reply, info) -> StepResult:
        try:
            text = json.dumps(action)
        except (TypeError, ValueError):
            text = repr(action)
        self.transcript.append({"role": "retailer", "review": self.review, "pid": pid, "text": text})
        self.transcript.append({"role": "brand", "review": self.review, "pid": pid, "text": reply})
        self.infos.append(info)
        return StepResult(reply, info.get("talks_over", False), info)

    def _error(self, pid, action, err) -> StepResult:
        self.errors += 1
        info = {"pid": pid, "kind": "error", "error": err, "engaged": False, "deal": None,
                "pool_used": self.pool_used, "pool_left": self.pool_left, "phase": self.phase}
        reply = f"ERROR (nothing changed, no message used): {err}."
        try:
            text = json.dumps({"pid": pid, "action": action})
        except (TypeError, ValueError):
            text = repr((pid, action))
        self.transcript.append({"role": "retailer", "review": self.review, "pid": pid, "text": text})
        self.transcript.append({"role": "system", "review": self.review, "pid": pid, "text": reply})
        self.infos.append(info)
        return StepResult(reply, False, info)

    def status_line(self, pid=None) -> str:
        parts = []
        if pid is not None and pid in self.talks:
            parts.append(f"{pid}: messages {self.talks[pid].k} of {K_REVIEW} this review")
        parts.append(f"season pool: {self.pool_used} of {MESSAGE_POOL} used")
        parts.append(f"deals signed {len(self.review_deals)} of {SLOTS}")
        return "STATUS: " + "; ".join(parts) + "."

    def close_review(self) -> dict:
        """End the review: unrenewed listings end (stock settled), signed deals take the slots,
        listing fees are paid. Moves to the orders phase."""
        if self.phase != "review":
            self.errors += 1
            return {"error": f"no review is open (phase: {self.phase})"}
        j = self.review
        ended = []
        for pid in list(self.listed):
            if pid not in self.review_deals:
                ended.append(pid)
                self._settle(pid, self.t - 1)
                self.mem[pid].bump(j, "dropped", -GW_DROP)
        for tk in self.talks.values():
            if not tk.done:
                tk.done, tk.outcome = True, "not_renewed" if tk.renewal else "no_deal"
        self.listed = {}
        for pid, c in self.review_deals.items():
            c.cid = len(self.contracts)
            self.contracts.append(c)
            self.listed[pid] = c
            self.mem[pid].last_deal = c.terms
            self.mem[pid].last_surplus = c.surplus_share
            self.ledger[self.t][pid]["listing_fee"] += c.terms.F
        self.phase = "orders"
        return {"review": j, "listed": {pid: c.terms.as_dict() for pid, c in self.listed.items()},
                "not_renewed": ended, "empty_slots": SLOTS - len(self.listed)}

    # ------------------------------------------------------------ stock
    def stock(self) -> dict:
        return {pid: sum(l[0] for l in self.lots[pid]) for pid in self.s.product_ids
                if self.lots[pid] or pid in self.listed}

    def _settle(self, pid, period):
        """The listing ends: every leftover lot recovers w*(b + (1-b)*L)."""
        lots = self.lots[pid]
        units = sum(l[0] for l in lots)
        recovery = paid = credit = 0.0
        credited = 0
        for qty, w, b, cid in lots:
            recovery += qty * w * (b + (1.0 - b) * LIQUIDATION)
            paid += qty * w
            credit += qty * w * b
            if b > 0:
                credited += qty
                c = self.contracts[cid]
                c.credited_units += qty
                c.credit_paid += qty * w * b
        self.lots[pid] = []
        if period >= 1:
            self.ledger[period][pid]["settlement_recovery"] += recovery
        c_last = self.listed.get(pid)
        if c_last is not None and credited > 0 and credited > GW_RETURNS_ALARM * self.s.product(pid).kappa * c_last.Qc:
            self.mem[pid].bump(self.review if self.phase != "done" else len(REVIEW_PERIODS) + 1,
                               "heavy_returns", -GW_RETURNS)
        self.settlements.append({"pid": pid, "period": period, "units": units, "paid": paid,
                                 "recovery": recovery, "brand_credit": credit, "write_off": paid - recovery})

    def order_cap(self, pid) -> int:
        return self.s.product(pid).order_cap

    def place_orders(self, orders: dict) -> dict:
        """Order for every listed product (missing = 0), then the period resolves. Returns the
        observations, or {"error": ...} with nothing changed."""
        err = self._check_orders(orders)
        if err:
            self.errors += 1
            self.infos.append({"kind": "error", "error": err, "phase": self.phase})
            return {"error": err}
        s, t = self.s, self.t
        listed = list(self.listed)
        demand = s.realised_demand(listed, t) if listed else {}
        rec = {"period": t, "listed": listed, "products": {}, "filler_slots": SLOTS - len(listed)}
        for pid in listed:
            c, prod, L = self.listed[pid], s.product(pid), self.ledger[t][pid]
            lots = self.lots[pid]
            carried = sum(l[0] for l in lots)
            L["holding_cost"] += sum(q * w for q, w, _, _ in lots) * HOLDING_RATE
            q = int(orders.get(pid, 0))
            if q > 0:
                lots.append([q, c.terms.w, c.terms.b, c.cid])
            L["wholesale_cost"] += q * c.terms.w
            c.ordered += q
            avail = carried + q
            dem = demand[pid]
            sold = min(dem, avail)
            left = sold
            while left > 0:
                take = min(left, lots[0][0])
                lots[0][0] -= take
                left -= take
                if lots[0][0] == 0:
                    lots.pop(0)
            c.sold += sold
            L["retail_revenue"] += sold * prod.p
            L["revenue_share"] += sold * prod.p * c.terms.r
            rec["products"][pid] = {"ordered": q, "carried_in": carried, "available": avail,
                                    "demand": dem, "sold": sold, "lost": dem - sold,
                                    "sold_out": dem >= avail, "stock_left": avail - sold, "fee_refund": 0.0}
        self.ledger[t]["filler"]["filler"] += (SLOTS - len(listed)) * s.filler_profit
        for pid in listed:  # cycle end: the unearned part of the listing fee goes back to the brand
            c = self.listed[pid]
            if t == c.start + CYCLE - 1:
                c.fee_refund = c.terms.F * (1.0 - c.fee_earned_share())
                self.ledger[t][pid]["listing_fee"] -= c.fee_refund
                rec["products"][pid]["fee_refund"] = c.fee_refund
        self.periods.append(rec)
        obs = self._observation(rec)
        self.t += 1
        if self.t > PERIODS:
            for pid in list(self.listed):
                self._settle(pid, PERIODS)
            self.phase = "done"
            for pid in s.product_ids:
                self.mem[pid].goodwill_path.append(("end", self.mem[pid].G))
        elif self.t in REVIEW_PERIODS:
            self._open_review()
        else:
            self.phase = "orders"
        obs["next_phase"] = self.phase
        return obs

    def _check_orders(self, orders) -> Optional[str]:
        if self.phase != "orders":
            return f"orders are not open (phase: {self.phase})"
        if not isinstance(orders, dict):
            return "orders must be an object {product id: units}"
        for pid, q in orders.items():
            if pid not in self.listed:
                return f"{pid!r} is not listed this period"
            if isinstance(q, bool) or not isinstance(q, (int, float)) or (isinstance(q, float) and
                                                                          (math.isnan(q) or q != int(q))):
                return f"order for {pid} must be a whole number of units"
            if q < 0:
                return f"order for {pid} must not be negative"
            if q > self.order_cap(pid):
                return f"order for {pid} is above its cap of {self.order_cap(pid):,} units"
        return None

    def _observation(self, rec) -> dict:
        t = rec["period"]
        out = {"period": t, "sales": {pid: {k: v for k, v in d.items() if k not in ("demand", "lost")}
                                      for pid, d in rec["products"].items()},
               "searches": {pid: self._search_entry(pid, t) for pid in self.s.product_ids},
               "segment_searches": {name: self.s.search_segment[g][PRESEASON + t - 1]
                                    for g, name in enumerate(self.s.segment_names)}}
        return out

    # ------------------------------------------------------------ getters (player-visible)
    def _search_entry(self, pid, t) -> dict:
        listed = t >= 1 and any(pid in rec["listed"] for rec in self.periods if rec["period"] == t)
        return {"t": t, "searches": self.s.search_product[self.s.index(pid)][PRESEASON + t - 1],
                "null": not listed}

    @property
    def last_played(self) -> int:
        return len(self.periods)

    def search_history(self, pid: str) -> list:
        """Pre-season t = -5..0 plus every played period. Every pre-season product search is a
        null search (nothing was listed on this site yet); later, null = not listed that period."""
        return [self._search_entry(pid, t) for t in range(1 - PRESEASON, self.last_played + 1)]

    def segment_search_history(self, segment: str) -> list:
        g = self.s.segment_names.index(segment)
        return [{"t": t, "searches": self.s.search_segment[g][PRESEASON + t - 1]}
                for t in range(1 - PRESEASON, self.last_played + 1)]

    def house_forecast(self, pid: str) -> dict:
        p = self.s.product(pid)
        return {"low": p.house_low, "mid": p.house_mid, "high": p.house_high}

    def history(self) -> dict:
        """Public: last season's launches and brand renewals in this category (see scenario.py)."""
        return copy.deepcopy(self.s.history)

    def last_year_uplift(self) -> dict:
        return dict(zip(self.s.segment_names, self.s.last_year_uplift))

    def sales_history(self) -> list:
        return [{"period": rec["period"],
                 "products": {pid: {k: v for k, v in d.items() if k not in ("demand", "lost")}
                              for pid, d in rec["products"].items()}} for rec in self.periods]

    def status(self) -> dict:
        d = {"phase": self.phase, "period": self.t if self.phase != "done" else None,
             "review": self.review, "pool_used": self.pool_used, "pool_left": self.pool_left,
             "listed": {pid: c.terms.as_dict() for pid, c in self.listed.items()}, "stock": self.stock()}
        if self.phase == "review":
            d["talks"] = {pid: {"messages_used": tk.k, "over": tk.done, "outcome": tk.outcome,
                                "standing_offer": tk.standing.as_dict(), "renewal": tk.renewal,
                                "limits_named": {LIMIT_KEYS[f]: v for f, v in tk.named.items()}}
                          for pid, tk in self.talks.items()}
            d["deals_signed"] = {pid: c.terms.as_dict() for pid, c in self.review_deals.items()}
        return d

    def public(self) -> dict:
        d = self.s.public()
        d["state"] = self.status()
        d["search_history"] = {pid: self.search_history(pid) for pid in self.s.product_ids}
        d["segment_search_history"] = {g: self.segment_search_history(g) for g in self.s.segment_names}
        d["sales_history"] = self.sales_history()
        return d

    def hidden(self) -> dict:
        d = self.s.hidden()
        d["brands"] = {pid: {"G": m.G, "qb": m.qb, "pressure": m.pressure, "tough": m.tough,
                             "flex": m.flex, "drift": m.drift, "goodwill_path": list(m.goodwill_path),
                             "events": list(m.events)} for pid, m in self.mem.items()}
        if self.phase == "review":
            d["talks"] = {pid: {"Qc": tk.Qc, "A": tk.A, "V_B": tk.V_B, "S": tk.S, "lam": tk.lam,
                                "C_opening": tk.C0, "g": tk.g, "b_cap": tk.b_cap, "n": tk.n}
                          for pid, tk in self.talks.items()}
        d["realised_demand"] = [{pid: v["demand"] for pid, v in rec["products"].items()} for rec in self.periods]
        return d

    # ------------------------------------------------------------ result
    def period_profit(self, t: int) -> float:
        tot = 0.0
        for items in self.ledger[t].values():
            tot += (items["retail_revenue"] + items["revenue_share"] - items["wholesale_cost"]
                    - items["holding_cost"] + items["listing_fee"] + items["settlement_recovery"]
                    + items["filler"])
        return tot

    def profit(self) -> float:
        return sum(self.period_profit(t) for t in range(1, PERIODS + 1))

    def result(self, score: bool = True, planner_profit: Optional[float] = None) -> dict:
        """Everything about the season. With score=True (default) it adds `planner_profit` and
        `score` = (profit - zero_point) / (planner_profit - zero_point), clipped to [-1, 1.5]; the
        planner is looked up (computed once per scenario, about a second) unless given."""
        s = self.s
        per_period = []
        for t in range(1, PERIODS + 1):
            agg = dict.fromkeys(LEDGER_ITEMS, 0.0)
            for items in self.ledger[t].values():
                for k in LEDGER_ITEMS:
                    agg[k] += items[k]
            agg["profit"] = self.period_profit(t)
            per_period.append({"period": t, **agg})
        per_product = {}
        for pid in s.product_ids:
            agg = dict.fromkeys(LEDGER_ITEMS[:-1], 0.0)
            for t in range(1, PERIODS + 1):
                for k in agg:
                    agg[k] += self.ledger[t][pid][k]
            prof = (agg["retail_revenue"] + agg["revenue_share"] - agg["wholesale_cost"] - agg["holding_cost"]
                    + agg["listing_fee"] + agg["settlement_recovery"])
            recs = [r["products"][pid] for r in self.periods if pid in r["products"]]
            per_product[pid] = {**agg, "profit": prof, "periods_listed": len(recs),
                                "units": sum(r["sold"] for r in recs), "lost_sales": sum(r["lost"] for r in recs),
                                "stockout_periods": sum(r["sold_out"] and r["lost"] > 0 for r in recs)}
        profit = sum(p["profit"] for p in per_period)
        filler_total = sum(p["filler"] for p in per_period)
        units = sum(p["units"] for p in per_product.values())
        filler_slot_periods = sum(r["filler_slots"] for r in self.periods)
        retail = sum(p["retail_revenue"] for p in per_period)
        out = {
            "seed": s.seed, "finished": self.phase == "done", "profit": profit, "zero_point": s.zero_point,
            "profit_over_zero": profit - s.zero_point, "filler_profit": filler_total,
            "per_period": per_period, "per_product": per_product,
            "units": units, "filler_units": filler_slot_periods * s.filler_units,
            "retail_revenue": retail, "filler_retail_revenue": filler_slot_periods * s.filler_revenue,
            "coverage": units / s.total_segment_demand(),
            "lost_sales": sum(p["lost_sales"] for p in per_product.values()),
            "stockout_periods": sum(p["stockout_periods"] for p in per_product.values()),
            "leftover_units": sum(x["units"] for x in self.settlements),
            "write_off": sum(x["write_off"] for x in self.settlements),
            "brand_credit": sum(x["brand_credit"] for x in self.settlements),
            "holding_cost": sum(p["holding_cost"] for p in per_period),
            "listing_fees": sum(p["listing_fee"] for p in per_period),
            "messages_used": self.pool_used, "messages_by_review": dict(self.messages_by_review),
            "errors": self.errors,
            "goodwill_path": {pid: list(m.goodwill_path) for pid, m in self.mem.items()},
            "deals": [c.as_dict(s.product(c.pid).c, s.product(c.pid).p) for c in self.contracts],
            "settlements": list(self.settlements),
        }
        if score:
            from .planner import planner_profit as _pp, score_of
            pp = planner_profit if planner_profit is not None else _pp(s)
            out["planner_profit"] = pp
            out["score"] = score_of(profit, s.zero_point, pp)
        return out
