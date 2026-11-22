"""Where the gap between the scripted styles and the planner comes from (measurement players).

The reference planner orders exactly the realised demand, so it knows the pre-drawn demand noise (the
"dice"). These players take the planner apart one piece of knowledge at a time; `scripts/season_decompose.py`
prints the table. None of them is a legal player except `squeezer`: all read hidden truth.

  a planner_hindsight          the old reference (orders = realised demand: knows the dice)
  b planner_mean_orders        every hidden number except the dice; plan search re-run under the newsvendor rule
                               (this is now the score's reference, `planner.planner_profit`)
  c planner_public_orders      b's plan, orders from the styles' public ordering rule
  d planner_public_negotiation b's assortment and orders; negotiation by the public `squeeze` routine
  e planner_squeezer_assortment squeezer's per-cycle assortment fixed; messages/takes re-searched, rule of b
  f squeezer_mean_orders       squeezer with the newsvendor rule of b
  g assortment_oracle_only     b's assortment, squeezer's message habits and public ordering
  h squeezer                   reference
"""

from __future__ import annotations

from .env import SeasonEpisode
from .planner import Plan, execute, newsvendor_orders, plan_season
from .scenario import CYCLE, SLOTS, SeasonScenario
from .strategies import Squeezer, make_orders, play


def squeezer_assortment(sc: SeasonScenario) -> list:
    """The three per-cycle assortments squeezer actually listed on this scenario."""
    ep = Squeezer().play(SeasonEpisode(sc))
    return [list(ep.periods[2 * j]["listed"]) for j in range(3)]


class SqueezerMeanOrders(Squeezer):
    """squeezer, but orders from the true-mean newsvendor rule (not a legal player: reads hidden demand)."""
    name = "squeezer_mean_orders"

    def orders(self, ep):
        return newsvendor_orders(ep)


class FixedAssortmentSqueezer(Squeezer):
    """squeezer's messaging and public ordering on a given assortment per cycle (an assortment oracle)."""
    name = "assortment_oracle_only"

    def __init__(self, assort):
        self.assort = assort

    def review(self, ep):
        from .baselines import ACCEPT, NO_RENEW
        from .strategies import belief, squeeze
        want = set(self.assort[(ep.review - 1)])
        keep = []
        for pid in list(ep.renewal_offers()):
            if pid in want:
                keep.append(pid)
            else:
                ep.step_action(pid, NO_RENEW)
        new = [pid for pid in self.assort[ep.review - 1] if pid not in keep][:SLOTS - len(keep)]
        per, total = self._budget(ep, len(keep) + len(new))
        spare = total - per * (len(keep) + len(new))
        for pid in keep + new:
            m = per + (1 if spare > 0 else 0)
            spare -= 1
            if m <= 0:
                ep.step_action(pid, ACCEPT)
                continue
            squeeze(ep, pid, m, belief(ep, self.rd, pid, ep.t, True))


def decompose_seed(sc: SeasonScenario, budget: int) -> dict:
    """Profit of every decomposition player on one scenario, plus the reference numbers."""
    out = {}
    pa = plan_season(sc, budget, orders="dice")[1]
    plan_b, pb = plan_season(sc, budget, orders="mean")
    out["planner_hindsight"] = pa
    out["planner_mean_orders"] = pb
    out["planner_public_orders"] = execute(sc, plan_b, orders="public").profit()
    out["planner_public_negotiation"] = execute(sc, plan_b, orders="mean", neg="public").profit()
    sq_assort = squeezer_assortment(sc)
    out["planner_squeezer_assortment"] = plan_season(sc, budget, orders="mean", fixed=sq_assort)[1]
    out["squeezer_mean_orders"] = SqueezerMeanOrders().play(SeasonEpisode(sc)).profit()
    out["assortment_oracle_only"] = FixedAssortmentSqueezer(plan_b.assort).play(SeasonEpisode(sc)).profit()
    out["squeezer"] = Squeezer().play(SeasonEpisode(sc)).profit()
    out["zero"] = sc.zero_point
    return out
