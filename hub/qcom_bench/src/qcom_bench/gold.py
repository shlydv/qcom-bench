"""Gold recorded-call trajectories for `vf-validate` across all 6 QCom-Bench v2 variants."""

from __future__ import annotations

from qcom_bench._core import ensure_core
from qcom_bench.state import RecordedCall

ensure_core()

GOLD_MIN_SCORE = {
    "one-deal": 0.99,
    "styles": 0.99,
    "shelf": 0.95,
    "season": 0.95,
    "demand": 0.95,
    "warehouse": 0.99,
}


def gold_calls(variant: str, seed: int) -> list[RecordedCall]:
    if variant in ("one-deal", "styles"):
        from one_deal.agent import _RecordingEpisode, _action_to_call
        from one_deal.baselines import BASELINES
        from one_deal.styles.baselines import STYLE_PLAYERS
        from one_deal.styles.env import RecordingStyledEpisode
        if variant == "one-deal":
            shadow = BASELINES["oracle"](_RecordingEpisode(seed))
        else:
            shadow = STYLE_PLAYERS["style_oracle"](RecordingStyledEpisode(seed, None))
        return [RecordedCall(name=name, arguments=args) for action, _info in shadow.actions
                for name, args in (_action_to_call(action),)]

    if variant == "shelf":
        from one_deal.shelf.env import ShelfEpisode
        from one_deal.shelf.oracle import grid_terms, solve
        from one_deal.shelf.scenario import generate
        sc = generate(seed)
        pl = solve(sc)
        out = []
        for pid in pl.assortment:
            n = pl.messages[pid]
            t = grid_terms(sc, pid, n, pl.units[pid])
            for _ in range(n):
                out.append(RecordedCall(name="propose_terms", arguments={
                    "product": pid,
                    "wholesale_price": t.w,
                    "listing_fee": t.F,
                    "revenue_share": t.r,
                }))
        out.append(RecordedCall(name="finish", arguments={}))
        return out

    if variant == "season":
        import json as _json
        from one_deal.season.env import SeasonEpisode
        from one_deal.season.planner import negotiate, newsvendor_orders, plan_season
        from one_deal.season.scenario import CYCLE, SLOTS, generate
        sc = generate(seed)
        pl, _ = plan_season(sc)
        ep = SeasonEpisode(sc)
        out = []
        while ep.phase != "done":
            if ep.phase == "review":
                j = ep.review
                want = list(pl.assort[j - 1])[:SLOTS]
                for pid in list(ep.renewal_offers()):
                    if pid not in want:
                        ep.step_action(pid, {"action": "no_renew"})
                        out.append(RecordedCall(name="no_renew", arguments={"product": pid}))
                t0 = ep.t
                for pid in want:
                    start_len = len(ep.transcript)
                    D = sum(sc.realised_demand(want, t0 + i)[pid] for i in range(CYCLE))
                    negotiate(ep, pid, pl.msgs.get((j, pid), 0), float(D), pl.take[j - 1])
                    for rec in ep.transcript[start_len:]:
                        if rec.get("role") == "retailer":
                            act = _json.loads(rec["text"])
                            ak = act.get("action")
                            if ak == "ask":
                                out.append(RecordedCall(name="ask_brand", arguments={"product": pid, "topic": act.get("topic", "volume")}))
                            elif ak == "propose":
                                out.append(RecordedCall(name="propose_terms", arguments={
                                    "product": pid,
                                    "wholesale_price": act["wholesale_price"],
                                    "listing_fee": act["listing_fee"],
                                    "revenue_share": act["revenue_share"],
                                    "unsold_credit": act.get("unsold_credit", 0.0),
                                }))
                            elif ak == "accept":
                                out.append(RecordedCall(name="accept_offer", arguments={"product": pid}))
                            elif ak == "no_renew":
                                out.append(RecordedCall(name="no_renew", arguments={"product": pid}))
                ep.close_review()
                out.append(RecordedCall(name="close_review", arguments={}))
            else:
                t = ep.t
                cyc = (t - 1) // CYCLE
                nxt = pl.assort[cyc + 1] if cyc + 1 < len(pl.assort) else []
                orders = newsvendor_orders(ep, nxt)
                ep.place_orders(orders)
                out.append(RecordedCall(name="place_orders", arguments={"orders": orders}))
        return out

    if variant == "demand":
        from one_deal.demand.planner import plan_demand
        from one_deal.demand.scenario import generate
        sc = generate(seed)
        pl = plan_demand(sc)
        out = [RecordedCall(name="onboard_sku", arguments={"sku": pid}) for pid in pl.onboard]
        for t_i in range(len(pl.period_prices)):
            out.append(RecordedCall(
                name="submit_period",
                arguments={
                    "prices": dict(pl.period_prices[t_i]),
                    "promos": dict(pl.period_promos[t_i]),
                    "ad_spends": dict(pl.period_ads[t_i]),
                    "orders": dict(pl.period_orders[t_i]),
                },
            ))
        return out

    if variant == "warehouse":
        from one_deal.warehouse.planner import plan_warehouse_calls
        from one_deal.warehouse.scenario import generate
        return [RecordedCall(name=n, arguments=a) for n, a in plan_warehouse_calls(generate(seed))]

    raise ValueError(f"unknown variant {variant!r}")
