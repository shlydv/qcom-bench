"""Executable safety and economic invariants shared across all QCom-Bench world-model agents."""

from __future__ import annotations


class InvariantGuard:
    """Enforces hard economic/physical guardrails and counts prevented violations."""

    def __init__(self, enabled: bool = True):
        self.enabled = enabled
        self.checks_run = 0
        self.violations_prevented = 0

    def check_deal_above_fallback(self, gain_vs_fallback: float) -> bool:
        """Refuse any deal or proposal whose gain over outside option is negative."""
        self.checks_run += 1
        if not self.enabled:
            return True
        if gain_vs_fallback < -1e-6:
            self.violations_prevented += 1
            return False
        return True

    def check_capacity_budget(self, zone_used: float, zone_cap: float,
                              add_m3: float, soft_limit: float = 0.85) -> float:
        """Clamp additional m3 so projected utilization respects the soft congestion limit."""
        self.checks_run += 1
        if not self.enabled:
            return add_m3
        limit_m3 = zone_cap * soft_limit
        headroom = max(0.0, limit_m3 - zone_used)
        if add_m3 > headroom + 1e-9:
            self.violations_prevented += 1
            return headroom
        return add_m3

    def check_expiry_horizon(self, order_qty: int, on_hand: int,
                             expected_demand: float, shelf_life: int) -> int:
        """Clamp replenishment so total stock cannot exceed what sells before expiry."""
        self.checks_run += 1
        if not self.enabled:
            return order_qty
        max_total = int(round(expected_demand * max(1.0, float(shelf_life) * 0.92)))
        allowed = max(0, max_total - on_hand)
        if order_qty > allowed:
            self.violations_prevented += 1
            return allowed
        return order_qty

    def check_promo_fatigue_limit(self, consecutive_promos: int, promo_pct: float,
                                  max_consecutive: int = 2) -> float:
        """Suppress deep promo if the SKU already ran consecutive discounted periods."""
        self.checks_run += 1
        if not self.enabled:
            return promo_pct
        if promo_pct > 0.02 and consecutive_promos >= max_consecutive:
            self.violations_prevented += 1
            return 0.0
        return promo_pct

    def stats(self) -> dict:
        return {
            "enabled": self.enabled,
            "checks_run": self.checks_run,
            "violations_prevented": self.violations_prevented,
        }
