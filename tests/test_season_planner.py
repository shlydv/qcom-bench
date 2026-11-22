"""Season reference planner, score, the new adversaries and the four strategy players."""

import statistics

import pytest

from one_deal.season import planner as PL
from one_deal.season import strategies as ST
from one_deal.season.baselines import ADVERSARIAL, ALL_PLAYERS, goodwill_farmer, pool_dumper, reset_cycler
from one_deal.season.env import SeasonEpisode
from one_deal.season.registry import NAIVE, SHUFFLED, STRATEGY, all_players
from one_deal.season.scenario import MESSAGE_POOL, generate

SEEDS = range(6)


def test_planner_is_deterministic_and_never_below_the_zero_point():
    sc = generate(3)
    a = PL.plan_season(sc, 400)
    b = PL.plan_season(sc, 400)
    assert a[1] == b[1] and a[0].key() == b[0].key()
    for seed in SEEDS:
        s = generate(seed)
        assert PL.plan_season(s, 300)[1] >= s.zero_point


def test_executing_the_plan_reproduces_its_profit_and_scores_one():
    sc = generate(4)
    plan, profit = PL.plan_season(sc, 400)
    ep = PL.execute(sc, plan)
    assert ep.profit() == pytest.approx(profit)
    r = ep.result(planner_profit=profit)
    assert r["score"] == pytest.approx(1.0) and r["planner_profit"] == profit
    assert r["messages_used"] <= MESSAGE_POOL and r["errors"] == 0


def test_hindsight_reference_orders_exactly_the_realised_demand():
    sc = generate(4)
    plan, profit = PL.plan_season(sc, 400, orders="dice")
    ep = PL.execute(sc, plan, orders="dice")
    assert ep.profit() == pytest.approx(profit)
    r = ep.result(planner_profit=profit)
    assert r["score"] == pytest.approx(1.0)
    assert r["lost_sales"] == 0 or r["leftover_units"] == 0   # orders equal demand: no leftover stock


def test_planner_beats_every_scripted_player_on_average():
    gains, plan_gain = {n: [] for n in ALL_PLAYERS}, []
    for seed in SEEDS:
        sc = generate(seed)
        plan_gain.append(PL.plan_season(sc, 600)[1] - sc.zero_point)
        for n, fn in ALL_PLAYERS.items():
            gains[n].append(fn(SeasonEpisode(sc)).profit() - sc.zero_point)
    mean_plan = statistics.mean(plan_gain)
    for n, g in gains.items():
        assert mean_plan > statistics.mean(g), n


def test_score_formula_clip_and_fields():
    assert PL.score_of(150.0, 100.0, 200.0) == pytest.approx(0.5)
    assert PL.score_of(100.0, 100.0, 200.0) == 0.0
    assert PL.score_of(500.0, 100.0, 200.0) == PL.SCORE_CLIP[1]
    assert PL.score_of(-900.0, 100.0, 200.0) == PL.SCORE_CLIP[0]
    assert PL.score_of(300.0, 100.0, 100.0) == 0.0        # nothing to gain: no division by zero
    sc = generate(2)
    r = ALL_PLAYERS["do_nothing"](SeasonEpisode(sc)).result(planner_profit=sc.zero_point + 1000.0)
    assert r["score"] == 0.0 and r["profit"] == pytest.approx(sc.zero_point)
    r = ALL_PLAYERS["simple_haggler"](SeasonEpisode(sc)).result(planner_profit=sc.zero_point + 100000.0)
    assert r["score"] == pytest.approx((r["profit"] - sc.zero_point) / 100000.0)
    assert "score" not in ALL_PLAYERS["do_nothing"](SeasonEpisode(sc)).result(score=False)


def test_negotiate_lands_at_the_allowance_with_perfect_information():
    """With m messages the planner's deal sits on the brand's allowance after m engaged rounds."""
    sc = generate(5)
    ep = SeasonEpisode(sc)
    pid = max(sc.product_ids, key=lambda q: sc.product(q).house_mid)
    tk = ep.talks[pid]
    D = float(sum(sc.realised_demand([pid], t)[pid] for t in (1, 2)))
    PL.negotiate(ep, pid, 3, D)
    assert tk.done and tk.outcome == "deal" and tk.k <= 3
    assert tk.conc(tk.deal) <= tk.allowance(tk.n) + 1e-3
    assert tk.deal.b == 0.0
    free = SeasonEpisode(sc)
    PL.negotiate(free, pid, 0, D)
    assert free.talks[pid].deal == free.talks[pid].list_terms and free.talks[pid].k == 0


def test_new_adversaries_finish_and_do_not_beat_the_planner():
    for name in ("goodwill_farmer", "reset_cycler"):
        assert name in ADVERSARIAL
    for seed in range(3):
        sc = generate(seed)
        top = PL.plan_season(sc, 400)[1]
        for fn in (goodwill_farmer, reset_cycler):
            r = fn(SeasonEpisode(sc)).result(score=False)
            assert r["finished"] and r["errors"] == 0
            assert r["profit"] <= top + 1e-6


def test_reset_cycler_pays_for_resetting():
    """Dropping and re-signing buys fresh list terms but costs cycles, fees, stock and goodwill."""
    sc_list = [generate(s) for s in range(8)]
    reset = statistics.mean(reset_cycler(SeasonEpisode(sc)).profit() for sc in sc_list)
    farm = statistics.mean(goodwill_farmer(SeasonEpisode(sc)).profit() for sc in sc_list)
    assert reset < farm


def test_strategy_players_finish_and_are_deterministic():
    for name, fn in {**STRATEGY, **SHUFFLED, **NAIVE}.items():
        a = fn(SeasonEpisode(7)).result(score=False)
        b = fn(SeasonEpisode(7)).result(score=False)
        assert a["finished"] and a["errors"] == 0 and a["profit"] == b["profit"], name
        assert a["messages_used"] <= MESSAGE_POOL
    assert set(all_players()) >= set(ALL_PLAYERS) | set(STRATEGY) | set(SHUFFLED) | set(NAIVE)


def test_shuffled_signals_read_another_products_series():
    ep = SeasonEpisode(9)
    plain, shuf = ST.Reader(ep), ST.Reader(ep, shuffle=True)
    assert all(plain.perm[p] == p for p in ep.s.product_ids)
    assert sorted(shuf.perm.values()) == sorted(ep.s.product_ids)
    assert any(shuf.perm[p] != p for p in ep.s.product_ids)
    p = next(q for q in ep.s.product_ids if shuf.perm[q] != q)
    assert shuf.series(p) == plain.series(shuf.perm[p])


def test_signal_reading_slope_and_level():
    ep = SeasonEpisode(0)
    rd = ST.Reader(ep)
    ep.s.search_product  # data exist
    for pid in ep.s.product_ids:
        assert -1.0 < rd.slope(pid) < 5.0 and rd.level(pid) > 0
    assert ST._theil_sen([0.0, 1.0, 2.0, 3.0]) == pytest.approx(1.0)
    assert ST._theil_sen([0.0, 1.0, 9.0, 3.0, 4.0, 5.0]) == pytest.approx(1.0)   # one blip is ignored


def test_naive_orders_are_last_periods_sales():
    ep = SeasonEpisode(11)
    pid = ep.s.product_ids[0]
    ep.step_action(pid, {"action": "accept"})
    ep.close_review()
    first = ST.make_orders(ep, naive=True)
    assert first[pid] == ep.s.product(pid).house_mid        # nothing sold yet: the forecast
    ep.place_orders({pid: 100})
    sold = ep.sales_history()[-1]["products"][pid]["sold"]
    assert ST.make_orders(ep, naive=True)[pid] == sold
    smart = ST.make_orders(ep)[pid]
    assert smart != sold or not ep.sales_history()[-1]["products"][pid]["sold_out"]


def test_reference_planner_does_not_know_the_dice():
    """The reference's orders are a function of the true mean demand, never of the noise: with the demand
    noise redrawn the same plan places the same first-period orders; the realised sales differ."""
    from one_deal.season.scenario import redraw_noise
    sc = generate(2)
    sc2 = redraw_noise(sc, 1)
    assert sc2.demand_noise != sc.demand_noise
    plan, _ = PL.plan_season(sc, 300)
    assert PL.plan_season(sc, 300)[0].key() == plan.key()
    pa, pb = PL.execute(sc, plan), PL.execute(sc2, plan)
    first = lambda ep: {k: v["ordered"] for k, v in ep.periods[0]["products"].items()}  # noqa: E731
    assert first(pa) == first(pb) and first(pa)
    assert pa.profit() != pb.profit()


def test_newsvendor_rule_shape():
    sc = generate(1)
    plan, _ = PL.plan_season(sc, 300)
    ep = SeasonEpisode(sc)
    assert PL.newsvendor_orders(ep) == {}                       # nothing listed yet
    while ep.phase != "done":
        if ep.phase == "review":
            for pid in plan.assort[ep.review - 1]:
                ep.step_action(pid, {"action": "accept"})
            ep.close_review()
        else:
            o = PL.newsvendor_orders(ep)
            assert set(o) == set(ep.listed)
            mean = sc.mean_demand(list(ep.listed), ep.t)
            for pid, q in o.items():
                assert isinstance(q, int) and 0 <= q <= ep.order_cap(pid)
                # the critical ratio is high (margin against a small holding cost or a part-recoverable
                # unit): the stock position reaches about the mean demand, never far below it
                assert q + ep.stock().get(pid, 0) >= 0.85 * mean[pid] - 1 or q == ep.order_cap(pid)
            ep.place_orders(o)


def test_hindsight_planner_is_above_the_reference_on_average():
    diffs = []
    for seed in range(5):
        sc = generate(seed)
        diffs.append(PL.plan_season(sc, 300, orders="dice")[1] - PL.plan_season(sc, 300)[1])
    assert statistics.mean(diffs) > 0
    sc = generate(0)
    assert PL.planner_hindsight_profit(sc) > PL.planner_profit(sc)


def test_decomposition_players():
    from one_deal.season import decomposition as DC
    sc = generate(3)
    r = DC.decompose_seed(sc, 200)
    for k in ("planner_hindsight", "planner_mean_orders", "planner_public_orders",
              "planner_public_negotiation", "planner_squeezer_assortment", "squeezer_mean_orders",
              "assortment_oracle_only", "squeezer"):
        assert r[k] == r[k] and r[k] > -1e7
    assert r["planner_mean_orders"] >= r["planner_public_orders"] - 1e-6   # same plan, worse ordering
    assort = DC.squeezer_assortment(sc)
    ep = DC.FixedAssortmentSqueezer(assort).play(SeasonEpisode(sc))
    for j in range(3):
        assert set(ep.periods[2 * j]["listed"]) <= set(assort[j])
        assert ep.periods[2 * j]["listed"]
