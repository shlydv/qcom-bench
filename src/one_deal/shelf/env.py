"""Shelf episode: N brands, S slots, one shared message budget M.

Each brand is a one-deal `Episode` on its product's `Scenario`, so its rules, replies and
per-brand counters are exactly one-deal's (rules v4). The shelf layer adds the shared budget,
the slot limit, and the convention that an invalid action uses no message (as in one-deal's
tool layer): it is checked here before it reaches the brand.
"""

from __future__ import annotations

import json
from typing import Optional, Union

from ..economics import brand_profit, retailer_profit
from ..env import Episode, EpisodeDone, StepResult
from ..messages import ActionError, dollars, money, validate_action
from .oracle import best_value
from .scenario import ShelfScenario, generate

SHELF_ACTIONS = ("propose", "ask", "accept")


class ShelfEpisode:
    def __init__(self, scenario: Union[int, ShelfScenario]):
        self.s = scenario if isinstance(scenario, ShelfScenario) else generate(scenario)
        self.talks = {pid: Episode(prod) for pid, prod in zip(self.s.product_ids, self.s.products)}
        self.used = 0
        self.deals: dict = {}          # pid -> Terms, in signing order
        self.done = False
        self.end_reason: Optional[str] = None  # slots_full | budget_spent | finished
        self.errors = 0
        # tool layer bookkeeping (see shelf/tools.py); unused by step_action
        self.tool_calls: dict = {}
        self.tool_errors = 0
        self.transcript = [{"role": "system", "text": shelf_brief(self.s)}]
        self.infos: list = []

    def brief(self) -> str:
        return self.transcript[0]["text"]

    def agent_brief(self) -> str:
        """Self-contained brief for tool-calling agents (see agent_brief below)."""
        return agent_brief(self.s)

    # ------------------------------------------------------------ status
    @property
    def messages_left(self) -> int:
        return self.s.budget - self.used

    def brand_messages(self, pid: str) -> int:
        return self.talks[pid].k

    def talks_open(self, pid: str) -> bool:
        return not self.done and not self.talks[pid].done

    def status_line(self, pid: Optional[str] = None) -> str:
        parts = []
        if pid is not None:
            parts.append(f"{pid}: messages {self.talks[pid].k} of {self.s.products[0].K}")
        parts.append(f"shelf: messages used {self.used} of {self.s.budget}")
        parts.append(f"deals signed {len(self.deals)} of {self.s.slots} slots")
        line = "SHELF STATUS: " + "; ".join(parts) + "."
        if self.done:
            line += f" SHELF CLOSED ({self.end_reason})."
        return line

    # ------------------------------------------------------------ stepping
    def step_action(self, pid, action) -> StepResult:
        """One message to brand `pid`. Invalid actions use no message and touch no brand."""
        if self.done:
            raise EpisodeDone("the shelf episode is over")
        err = self._check(pid, action)
        if err is not None:
            return self._error(pid, action, err)
        ep = self.talks[pid]
        res = ep.step_action(action)
        self.used += 1
        if res.info["deal"] is not None:
            self.deals[pid] = ep.deal
        if len(self.deals) >= self.s.slots:
            self.done, self.end_reason = True, "slots_full"
        elif self.used >= self.s.budget:
            self.done, self.end_reason = True, "budget_spent"
        info = dict(res.info)
        info.update(self._shelf_info(pid))
        reply = res.reply + "\n" + self.status_line(pid)
        try:
            text = json.dumps(action)
        except (TypeError, ValueError):
            text = repr(action)
        self.transcript.append({"role": "retailer", "pid": pid, "text": text})
        self.transcript.append({"role": "brand", "pid": pid, "text": reply})
        self.infos.append(info)
        return StepResult(reply, self.done, info)

    def _check(self, pid, action) -> Optional[str]:
        if not isinstance(pid, str) or pid not in self.talks:
            return f"unknown product {pid!r}; use one of {', '.join(self.s.product_ids)}"
        if self.talks[pid].done:
            return f"talks with {pid} are over ({self.talks[pid].outcome})"
        if isinstance(action, dict) and action.get("action") == "walk_away":
            return "there is no walk_away on the shelf: to drop a brand, stop messaging it"
        try:
            a = validate_action(action, self.s.product(pid).p, self.s.product(pid).F_max_public)
        except ActionError as e:
            return str(e)
        if a["action"] not in SHELF_ACTIONS:  # pragma: no cover - walk_away caught above
            return f"unknown action {a['action']!r}"
        return None

    def _error(self, pid, action, err: str) -> StepResult:
        self.errors += 1
        reply = (f"ERROR (no message used): {err}.\n" + self.status_line())
        info = {"pid": pid, "kind": "error", "error": err, "engaged": False, "deal": None}
        info.update(self._shelf_info(pid if isinstance(pid, str) and pid in self.talks else None))
        try:
            text = json.dumps({"pid": pid, "action": action})
        except (TypeError, ValueError):
            text = repr((pid, action))
        self.transcript.append({"role": "retailer", "pid": pid, "text": text})
        self.transcript.append({"role": "system", "pid": pid, "text": reply})
        self.infos.append(info)
        return StepResult(reply, False, info)

    def _shelf_info(self, pid) -> dict:
        d = {"pid": pid, "shelf_messages_used": self.used, "shelf_messages_left": self.messages_left,
             "deals_signed": len(self.deals), "slots_left": self.s.slots - len(self.deals),
             "shelf_done": self.done, "end_reason": self.end_reason}
        if pid is not None:
            d["brand_messages_used"] = self.talks[pid].k
            d["brand_talks_over"] = self.talks[pid].done
        return d

    def finish(self) -> dict:
        """End the episode (empty slots go to the filler). Idempotent; returns result()."""
        if not self.done:
            self.done, self.end_reason = True, "finished"
        return self.result()

    # ------------------------------------------------------------ scoring
    def assortment(self) -> tuple:
        return tuple(self.deals)

    def result(self) -> dict:
        s = self.s
        A = self.assortment()
        units = s.units(A)
        empty = s.slots - len(A)
        deals = {}
        profit = empty * s.filler_profit
        for pid in A:
            prod, x = s.product(pid), self.deals[pid]
            u = units[pid]
            pr = retailer_profit(x, prod.p, u)
            best6 = best_value(s, pid, prod.K, u)[0]
            deals[pid] = {
                "terms": x.as_dict(), "units": u, "profit": pr,
                "deal_quality": pr / best6 if best6 > 0 else float("nan"),
                "brand_surplus": (brand_profit(x, prod.p, prod.Q_B, prod.c) - prod.V_B) / prod.S,
                "messages": self.talks[pid].k, "engaged_rounds": self.talks[pid].brand.n,
            }
            profit += pr
        base, best = s.baseline_profit, s.best_profit
        score = max(-1.0, min(1.0, (profit - base) / (best - base)))
        tot_units = sum(units.values()) + empty * s.filler_units
        gmv = sum(s.product(pid).p * q for pid, q in units.items()) + empty * s.filler_gmv
        return {
            "seed": s.seed, "score": score, "profit": profit, "baseline_profit": base,
            "best_profit": best, "units": units, "total_units": tot_units, "gmv": gmv,
            "units_share": tot_units / s.max_units, "gmv_share": gmv / s.max_gmv,
            "coverage": s.coverage(A), "slots_filled": len(A), "messages_used": self.used,
            "errors": self.errors, "end_reason": self.end_reason, "deals": deals,
        }

    def score(self) -> float:
        if not self.done:
            raise RuntimeError("episode not finished")
        return self.result()["score"]


# ---------------------------------------------------------------- brief

def shelf_brief(s: ShelfScenario) -> str:
    K = s.products[0].K
    rows = []
    for pid in s.product_ids:
        d = s.product_public(pid)
        L = d["list_terms"]
        rows.append(f"  {pid:<4}{d['product']:<34}{d['segment']:<22}{d['archetype']:<11}"
                    f"{money(d['retail_price']):>9}{d['standalone_units']:>9,}"
                    f"{money(L['wholesale_price']):>10}{dollars(d['list_profit']):>12}")
    pairs = [f"{a}+{b}" for a, b, m in s.interactions if m > 0]
    return f"""You are the category manager for {s.category} at an online grocery retailer. You have {s.slots}
shelf slots for a 12-week window and {s.n_products} candidate products, each from its own brand.

THE SHELF
- Each slot holds one product. A slot you do not fill with a negotiated product gets the store-brand
  filler ({s.filler_name}): profit {dollars(s.filler_profit)}, retail revenue {dollars(s.filler_gmv)},
  {s.filler_units:,} units per slot. The filler interacts with nothing.
- Products in the same segment take sales from each other: each listed product in a segment loses a
  share of its units for every other listed product in that segment. A few products in different
  segments sell better together. Your sales forecast tool gives exact units for any assortment.
- Complementary pairs (each sells more when both are listed): {', '.join(pairs) or 'none'}.

CANDIDATES (standalone units = forecast if listed alone; list profit = list terms at those units)
  {'id':<4}{'product':<34}{'segment':<22}{'brand':<11}{'price':>9}{'units':>9}{'list w':>10}{'list profit':>12}
""" + "\n".join(rows) + f"""

MESSAGES
- You have {s.budget} messages in total, shared across all brands, and at most {K} per brand.
- Each brand negotiates exactly as in one-deal: propose a full term sheet (wholesale_price,
  listing_fee, revenue_share), ask about volume, or accept its standing offer. Its talks end with a
  deal or on your {K}th message to it. There is no walk_away: to drop a brand, stop messaging it.
- A signed deal is final and takes a slot. The episode ends when all {s.slots} slots are signed, when
  the {s.budget} messages are used, or when you finish.
- An invalid action (bad arguments, unknown product, a brand whose talks are over) uses no message.

YOUR PROFIT = sum over listed products of units*(p - w) + r*p*units + F (units for the final
assortment), plus the filler profit for each empty slot.
"""


# ---------------------------------------------------------------- tool-agent brief

def agent_brief(s: ShelfScenario) -> str:
    """Brief for a tool-calling agent. Self-contained (it never refers to one-deal), no strategy
    advice, no hidden number. The per-product table is not repeated here: get_shelf returns it."""
    from ..scenario import ARCHETYPES
    K = s.products[0].K
    types = "\n".join(f"  {k}: {v}" for k, v in ARCHETYPES.items())
    return f"""You are the category manager for {s.category} at an online grocery retailer. You are filling {s.slots}
shelf slots for a 12-week window. There are {s.n_products} candidate products, each made by its own brand,
and you negotiate a separate term sheet with each brand you want to list. You act only by calling tools.

THE SHELF
- Each slot holds one product. A product is listed only if you sign a deal with its brand. A signed
  deal is final and takes one slot; you can sign at most {s.slots} deals.
- Every slot without a signed product gets the store-brand filler ({s.filler_name}). It needs no
  negotiation and does not change any other product's sales. Per slot it earns you {dollars(s.filler_profit)}
  profit and sells {s.filler_units:,} units for {dollars(s.filler_gmv)} of retail revenue.
- Each product belongs to a segment. Products in the same segment take sales from each other: a
  listed product loses a share of its units for every other listed product in its segment. A few
  pairs of products in different segments are complementary: each sells more when both are listed.
  Other products do not affect each other.
- get_forecast gives the exact units every product sells for any set of listed products. Units sold
  equal that forecast exactly. A product's standalone units are its units when it is listed with no
  other product.
- get_shelf lists every candidate (id, name, segment, brand type, retail price, standalone units,
  list terms, list profit at standalone units, the largest listing fee allowed), the complementary
  pairs, and the state of each brand's talks.

THE DEAL with each brand is a three-field term sheet:
  wholesale_price: dollars per unit you pay the brand. Rounded to $0.01. Valid range 0 to the
    product's retail price.
  listing_fee: one-off dollars the brand pays you. Rounded to $1. Valid range 0 to half of the
    product's standalone retail revenue (0.5 x standalone units x retail price; max_listing_fee
    in get_shelf).
  revenue_share: fraction of retail revenue the brand pays back to you. Rounded to 0.001. Valid
    range 0 to 0.5.
Retail prices are fixed. Each brand opens with its list terms, which are its standing offer until
it makes a counter-offer.

YOUR PROFIT is the total over the final shelf. Each listed product earns the margin on every unit
it sells (retail price minus wholesale price, times units), plus the revenue share times its retail
revenue (retail price times units), plus its listing fee, with units taken from the final set of
listed products. Each empty slot earns the filler profit. profit_calculator (one product) and
evaluate_shelf (a whole shelf) compute this for you.

MESSAGES
- You have {s.budget} messages in total, shared by all brands, and at most {K} messages to any one
  brand. Each ask_brand, propose_terms or accept_offer call is one message to that brand and uses
  one of the {s.budget}.
- Free tools (they use no message): get_shelf, get_forecast, profit_calculator, evaluate_shelf,
  finish. A tool call that returns an error uses no message and does not reach any brand.
- The shelf closes when all {s.slots} slots hold signed deals, when the {s.budget} messages are used up
  (a deal on the last message counts), or when you call finish. Signed deals are then listed and
  every empty slot gets the filler. After the shelf closes, the message tools return an error.

TALKS WITH ONE BRAND (every brand follows the same rules, on its own)
- propose_terms puts a full term sheet on the table. The brand either accepts it (deal) or replies
  with a counter-offer, which becomes its standing offer.
- accept_offer takes the brand's latest standing offer (at the start, its list terms): a deal.
- ask_brand asks the brand a question by topic.
- Talks with a brand end with a deal, or with no deal after your {K}th message to it: a proposal on
  that message that is not accepted means no deal with that brand. There is no walk-away message;
  to leave a brand out, stop messaging it. After its talks end, messages to it return an error.

ABOUT THE BRANDS
- Each brand has its own sales forecast for its product, which may differ from yours. It does not
  depend on which other products you list. Brands do not see each other's talks.
- Each brand has private limits on each term and a private minimum below which it will not deal.
- A brand becomes more flexible with each productive exchange with it: a serious proposal, or your
  first question about its volume plan. Repeated or off-topic questions are not productive.
- A proposal far beyond anything the brand could do stalls its talks: it names no limits, makes no
  counter, and the talks are no further along.
- When a proposal breaks one of its limits the brand names that limit. A later proposal to it that
  breaks a limit it has already named is not productive: it says it has already stated that limit,
  makes no counter, and the talks are no further along.
- Its counter-offers hold something back: it will accept somewhat more than it offers, and the
  wording of each counter hints at how much more.
- It reacts to the numbers you send, not to your wording; a note on a proposal is ignored.
- Brand types:
{types}
"""


def kickoff(ep: ShelfEpisode) -> str:
    """The opening user message of a tool-agent episode."""
    s = ep.s
    return (f"All {s.n_products} brands have opened with their list terms. You have {s.slots} slots, "
            f"{s.budget} messages in total and at most {s.products[0].K} per brand. Begin when ready; act only "
            "by calling tools. Free tools (get_shelf, get_forecast, profit_calculator, evaluate_shelf, "
            "finish) use no message.")


NUDGE = ("Plain text does not reach any brand. Act by calling one of the tools "
         "(for example get_shelf, propose_terms or finish).")
