"""Agent brief and kickoff text for the dark-store warehouse environment."""

from __future__ import annotations

from .scenario import CONGESTION_THRESHOLD, CYCLES, MARKDOWN_LIFT_SLOPE, MAX_MARKDOWN, OVERFLOW_PENALTY_PER_M3


def agent_brief(s) -> str:
    return f"""You are the dark-store fulfillment and inventory manager for a quick-commerce network of
{len(s.stores)} dark stores ({', '.join(st.store_id for st in s.stores)}) and {len(s.skus)} SKUs
(4 ambient, 4 cold/perishable). You run {CYCLES} two-day operating cycles. Act only by calling tools.

SCORING
- score = (your total profit - static_par profit) / (reference planner profit - static_par profit),
  clipped to -1.0..1.5. static_par orders fixed pre-season averages with no weather adjustment,
  transfers, markdowns, or congestion protection.

PHYSICAL & ECONOMIC RULES
- Each SKU has zone (ambient or cold), cube_m3, shelf_life (cycles), lead_time (1 or 2 cycles from
  Mother Warehouse), case_pack (order MOQ multiple), wholesale_cost, retail_price, transfer_cost,
  and disposal_cost.
- Dual-zone capacity: each store has separate ambient and cold m3 caps. Utilization above
  {CONGESTION_THRESHOLD:.0%} incurs quadratic pick-pack congestion SLA penalties. Exceeding 100%
  triggers emergency overflow fees (${OVERFLOW_PENALTY_PER_M3:.0f}/m3).
- FEFO aging: sales consume oldest unexpired lots first. At cycle end surviving lots age by +1;
  lots reaching age >= shelf_life spoil immediately (disposal fee + lost wholesale cost).
- Lateral transfers (transfer_stock) move stock same-cycle between stores preserving exact lot ages
  and charging per-unit transfer_cost.
- Clearance markdowns (markdown_batch, 0..{MAX_MARKDOWN:.0%}) boost cycle demand by
  1 + {MARKDOWN_LIFT_SLOPE:g} * discount on that SKU/store at reduced retail price.
- Unmet local demand spills partially to neighboring in-stock stores (charging extra rider cost);
  remaining unmet demand incurs stockout SLA penalties.
- Weather/event forecasts (get_forecasts) are noisy and may carry a systematic zone bias!
- Call submit_orders once per cycle to place MW orders (multiples of case_pack) and advance."""
