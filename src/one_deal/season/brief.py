"""The season's tool-agent brief and kickoff message. Self-contained, no strategy advice, no hidden number.
Every rule that affects the score is stated; the product table is not repeated (get_season returns it)."""

from __future__ import annotations

from ..scenario import ARCHETYPES
from .scenario import (CYCLE, FEE_EARN_SHARE, HOLDING_RATE, K_REVIEW, LIQUIDATION, MESSAGE_POOL, N_HIST_LAUNCHES,
                       N_HIST_RENEWALS, N_LAUNCHES, N_PRODUCTS, ORDER_CAP_MULT, PERIODS, REVIEW_PERIODS, SEARCH_PER_UNIT,
                       SLOTS)


def _d(x: float) -> str:
    return f"${x:,.0f}"


def agent_brief(s) -> str:
    types = "\n".join(f"  {k}: {v}" for k, v in ARCHETYPES.items())
    reviews = ", ".join(str(t) for t in REVIEW_PERIODS)
    return f"""You are the category manager for {s.category} at an online grocery retailer. You run it for {PERIODS} periods of
4 weeks with {SLOTS} shelf slots. There are {N_PRODUCTS} candidate products, each from its own brand: {N_LAUNCHES} new launches and
{N_PRODUCTS - N_LAUNCHES} established products. You act only by calling tools. Your score is your profit above doing nothing,
relative to a reference: score = (your season profit - the all-filler profit) / (the reference planner's profit - the
all-filler profit), clipped to -1..1.5. The reference knows every hidden number except the random demand noise.

THE SEASON
- Range reviews open before periods {reviews}. In a review you sign deals; a deal covers a cycle of {CYCLE} periods
  (periods 1-2, 3-4, 5-6) and the range cannot change inside it. After a review, every period you order stock for each
  listed product and the period plays out. After period {PERIODS} the season is over.
- A slot holds one listed product. A product is listed only through a deal; at most {SLOTS} deals per review. Every slot
  without a product holds the store-brand filler ({s.filler_name}): fixed profit, units and revenue per period
  (get_season), no effect on any other product. All-filler profit is your zero point.

DEMAND (never shown to you)
- Units sold in a period = min(demand, stock available); unmet demand is lost. Demand has a random factor of about
  +-12% per product and period, the same whatever you do.
- Products in one segment split that segment's demand: each listed product sells fewer units for every other listed
  product in its segment, and a second one adds less than the first. Other segments do not interact. Demand also
  trends up or down over the season, differently per product and segment.
- One public festival period lifts demand in some segments (last year's uplift per segment is given, with noise).
- The house forecast (low/mid/high units per period) is what the product sells standalone, made before the season and
  never updated. For established products it is about +-10%; for launches it is a wide range, informative but biased:
  launches vary - some flop, some do ok, some become hits - and how often each happens differs between categories.
- Search counts (get_searches) average {SEARCH_PER_UNIT:g} per unit of standalone demand, but each product has its own ratio,
  and a launch's ratio is noisier by an amount that differs between categories. get_history is last season in this
  category: {N_HIST_LAUNCHES} launches and {N_HIST_RENEWALS} brand renewals, with what happened.

TERM SHEETS (per cycle; the brand opens at its list terms: list wholesale price, no fee, no share, no credit)
  wholesale_price w: dollars per unit you pay, 0 to the retail price p. listing_fee F: dollars the brand pays you for the
  cycle, 0 to the product's max fee. revenue_share r: the brand pays r x p on every unit you sell, 0 to 0.5.
  unsold_credit b: share of w the brand refunds on units left unsold when the listing ends, 0 to 1 (steps of 0.05).
- The fee is paid at signing; at the end of the cycle the part you did not earn goes back to the brand. You earn it in
  proportion to the units you order over the cycle, in full once you have ordered {FEE_EARN_SHARE:.0%} of the brand's own cycle
  forecast (ask_brand 'volume' states it). A fee on a product you do not stock is refunded.

ORDERS AND STOCK
- Each period, for every listed product, order a whole number of units from 0 to its max order ({ORDER_CAP_MULT:g} x the house
  high); they arrive at once and you pay the contract w per unit ordered. Stock is used first in, first out.
- Stock carried into a period costs {HOLDING_RATE:.1%} of the price paid per unit. When a listing ends (not renewed, or after period
  {PERIODS}) each leftover unit recovers w x (b + (1 - b) x {LIQUIDATION:g}): the brand refunds the share b and the rest is
  liquidated at {LIQUIDATION:.0%}. Leftover stock of a renewed listing carries on instead.
- Profit per period = retail revenue on units sold + revenue share on units sold - wholesale cost of units ordered -
  holding cost + listing fee (net of the refund) + recovery on leftover stock + filler profit for empty slots.

MESSAGES
- One pool of {MESSAGE_POOL} messages for the whole season, and at most {K_REVIEW} to any one brand in one review. ask_brand and
  propose_terms use one each. Free: accept_offer, no_renew, close_review, place_orders and every information tool
  (get_season, get_status, get_offers, get_searches, get_history, get_records, profit_calculator). A call that returns
  an error uses no message and changes nothing.

TALKS WITH ONE BRAND (each brand follows the same rules, on its own, each review)
- propose_terms puts a full term sheet on the table: the brand accepts it (deal) or counters; its counter becomes its
  standing offer. accept_offer takes the standing offer: a deal. ask_brand asks by topic; brands only discuss their volume.
- A brand becomes more flexible with each productive exchange: a serious proposal, or your first question about its volume.
  Repeated or off-topic questions are not productive. A proposal far beyond anything the brand could do stalls: no
  counter, no limit named, nothing gained. A proposal that breaks a private limit gets the limit named; breaking a
  limit it already named again is not productive. Its counters hold something back, and the wording hints how much.
- Talks with a brand end with a deal or with your {K_REVIEW}th message to it that review (a proposal on it that is not
  accepted means no deal). To leave a brand out, do not sign it. Talks reset in the next review.
- Brand types:
{types}

RENEWALS AND MEMORY
- A brand you listed in the last cycle opens the next review with a renewal offer as its standing offer: its previous terms,
  moved back toward list terms if it was squeezed, is cold, or its product sold far above the house forecast. Accept it
  (free), negotiate (counters never fall below it), or no_renew. A renewal still open at close_review lapses. A product
  not renewed cannot be signed again in that review.
- Brands remember. A brand watches how its product really sells (stock-outs included, so under-ordering does not hide
  demand) and updates its own forecast: a product selling well above what the house forecast implies makes its brand
  tougher at the next review, well below makes it more flexible. How you treated a brand shows at the next review: a deal
  that left it little room cools it and its renewal offer comes back nearer list terms; a deal that left it a healthy
  share warms it (more room, a higher credit cap); dropping its listing, or returning many units under credit, cools it;
  an unlisted brand drifts tougher if its product is rising and more flexible if it is fading. How strongly brands
  remember differs between categories.
- You can see goodwill only through the brand: each counter-offer carries a sentence on how the relationship stands (warm,
  businesslike or wary), a warm brand counts your first productive exchange double, and a cold brand refuses to engage
  with your first proposal of a review.
"""


def kickoff(ep) -> str:
    """The opening user message of a tool-agent episode."""
    return (f"Review 1 is open: all {N_PRODUCTS} brands have opened with their list terms. {SLOTS} slots, {MESSAGE_POOL} messages "
            f"for the season, at most {K_REVIEW} per brand per review. Begin when ready; act only by calling tools. "
            "Start with get_season. Free tools (get_season, get_status, get_offers, get_searches, get_history, "
            "get_records, profit_calculator, accept_offer, no_renew, close_review, place_orders) use no message.")


NUDGE = ("Plain text does not reach any brand. Act by calling one of the tools "
         "(for example get_status, propose_terms, close_review or place_orders).")
