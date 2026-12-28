"""Agent brief and kickoff text for the demand & dynamic pricing environment."""

from __future__ import annotations

from .scenario import HOLDING_RATE, LIQUIDATION, MAX_ONBOARD, MAX_PROMO, PERIODS, PRESEASON, SEARCH_PER_UNIT


def agent_brief(s) -> str:
    return f"""You are the pricing and demand manager for {s.category} at a quick-commerce grocer.
You operate for {PERIODS} biweekly periods (12 weeks total). There are {len(s.active_ids)} active SKUs
and {len(s.gap_ids)} unlisted assortment-gap candidates (you may onboard up to {MAX_ONBOARD}).
Act only by calling tools.

SCORING
- score = (your total profit - do-nothing profit) / (reference planner profit - do-nothing profit),
  clipped to -1.0..1.5. The reference planner knows hidden demand parameters except random noise.

CUSTOMER SEGMENTS & DYNAMICS (hidden parameters)
- Three customer segments (convenience, value, loyal) choose between your active SKUs and an outside
  option according to price relative to each SKU's base price and customers' internal reference price,
  plus promos, ad spend, and underlying trends.
- Promo fatigue: discounting below the reference price lowers it quickly; raising price recovers it
  slowly. Frequent or alternating heavy discounts hurt future demand and margin.
- Cohort retention: stockouts (especially for convenience) and extreme markups (especially for value)
  shrink future customer cohorts; reliable fulfillment and fair pricing gradually recover them.
- One public festival period (get_market) lifts demand; last year's uplift is given with noise.
- Demand has +-10% random noise per SKU and period, independent of your actions.

4-WAY SEARCH TELEMETRY (get_search_telemetry)
- Every period emits: fulfilled_searches, oos_searches (stocked item ran out), price_bounce_searches
  (high price pushed shoppers away), and assortment_gap_searches (unlisted candidates).
- Pre-season covers t = -{PRESEASON - 1}..0 (averaging {SEARCH_PER_UNIT:g} searches per unit).
- Watch out for transient 1-period viral blips among gap candidates; onboarding charges a one-time fee.

INVENTORY, ADS & ACTIONS
- Order whole units each period up to order_cap; stock arrives immediately. Carrying stock costs
  {HOLDING_RATE:.1%} of unit cost per period. Leftover stock after period {PERIODS} liquidates at
  {LIQUIDATION:.0%} of unit cost.
- Each period you have an ad budget (get_market); ad spend has diminishing returns.
- Promo discounts range from 0 to {MAX_PROMO:.0%} off the SKU's set price.
- onboard_sku is optional (pricing phase, before submit_period). submit_period validates prices,
  promos, ad_spends, and orders, then advances the period. Invalid calls return {{"error": ...}}
  and change nothing."""
