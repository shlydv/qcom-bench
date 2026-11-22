"""Season scenario: determinism, shape, demand arithmetic, noise, search data; CLI; frozen guards."""

import collections
import math

import pytest

from one_deal import cli
from one_deal.season import scenario as S
from one_deal.season.scenario import generate


def test_deterministic_and_seed_stream_is_separate():
    assert generate(3) == generate(3)
    assert generate(3) != generate(4)
    assert generate(3).demand_noise == generate(3).demand_noise


def test_shape():
    for seed in range(50):
        s = generate(seed)
        assert len(s.products) == S.N_PRODUCTS and sum(p.launch for p in s.products) == S.N_LAUNCHES
        sizes = sorted(collections.Counter(p.segment for p in s.products).values(), reverse=True)
        assert tuple(sizes) == S.SEGMENT_SIZES
        assert s.festival_period in S.FESTIVAL_PERIODS
        for p in s.products:
            assert p.house_low < p.house_mid < p.house_high
            assert p.order_cap >= S.ORDER_CAP_MULT * p.house_high
            assert 0.0 <= p.b_cap <= 1.0 and abs(p.b_cap * 20 - round(p.b_cap * 20)) < 1e-9
            assert p.c < p.w_floor <= p.w0 < p.p
            assert len(s.search_product[s.index(p.pid)]) == S.PRESEASON + S.PERIODS
            assert (p.kind == "established") == (not p.launch)
        assert s.zero_point == S.PERIODS * S.SLOTS * s.filler_profit


def test_demand_arithmetic_by_hand():
    s = generate(0)
    seg = collections.defaultdict(list)
    for p in s.products:
        seg[p.segment].append(p.pid)
    g, pids = max(seg.items(), key=lambda kv: len(kv[1]))
    a, b = pids[0], pids[1]
    t = 2
    pa, pb = s.product(a), s.product(b)
    D = s.seg_base[g] * (1 + s.seg_trend[g]) ** (t - 1) * (s.festival_uplift[g] if t == s.festival_period else 1)
    aa = pa.appeal * (1 + pa.trend) ** (t - 1)
    ab = pb.appeal * (1 + pb.trend) ** (t - 1)
    m = s.mean_demand([a, b], t)
    assert m[a] == pytest.approx(D * aa / (1 + aa + ab))
    assert m[b] == pytest.approx(D * ab / (1 + aa + ab))
    alone = s.mean_demand([a], t)[a]
    assert alone == pytest.approx(D * aa / (1 + aa))
    assert m[a] < alone < m[a] + m[b]          # a second product grows the segment and splits it
    # products in other segments do not interact
    other = next(q for q in s.product_ids if s.product(q).segment != g)
    assert s.mean_demand([a, other], t)[a] == pytest.approx(alone)
    r = s.realised_demand([a, b], t)
    assert r[a] == math.floor(m[a] * s.demand_noise[s.index(a)][t - 1] + 0.5)


def test_festival_only_in_its_period():
    for seed in range(30):
        s = generate(seed)
        for g, u in enumerate(s.festival_uplift):
            for t in range(1, S.PERIODS + 1):
                base = s.seg_base[g] * (1 + s.seg_trend[g]) ** (t - 1)
                assert s.D(g, t) == pytest.approx(base * (u if t == s.festival_period else 1.0))


def test_launch_outcome_mix_and_noise_mean():
    kinds = collections.Counter()
    noise, hit_share = [], []
    for seed in range(1500):
        s = generate(seed)
        kinds.update(p.kind for p in s.products if p.launch)
        hit_share.append(s.hit_share)
        noise += [x for row in s.demand_noise for x in row]
    n = sum(kinds.values())
    # the hit share is a per-scenario regime draw (REGIME_HIT_SHARE); ok stays 25%, flops take the rest
    mean_hit = sum(hit_share) / len(hit_share)
    assert abs(kinds["hit"] / n - mean_hit) < 0.03 and abs(kinds["ok"] / n - 0.25) < 0.03
    assert abs(kinds["flop"] / n - (0.75 - mean_hit)) < 0.03
    assert abs(sum(noise) / len(noise) - 1.0) < 0.005


def test_house_forecast_is_informative():
    """Established mids sit within ~10% of the truth; launch mids are wide but correlated."""
    est_err, lx, ly = [], [], []
    for seed in range(300):
        s = generate(seed)
        for p in s.products:
            truth = s.standalone_mean(p.pid, 1)
            if p.launch:
                lx.append(math.log(p.house_mid))
                ly.append(math.log(truth))
            else:
                est_err.append(abs(p.house_mid / truth - 1))
    est_err.sort()
    assert est_err[int(0.9 * len(est_err))] < 0.12
    mx, my = sum(lx) / len(lx), sum(ly) / len(ly)
    cov = sum((x - mx) * (y - my) for x, y in zip(lx, ly))
    corr = cov / math.sqrt(sum((x - mx) ** 2 for x in lx) * sum((y - my) ** 2 for y in ly))
    assert corr > 0.5


def test_cli_season_show_and_baselines(capsys):
    assert cli.main(["season-show", "--seed", "2", "--player", "list_terms_top5"]) == 0
    out = capsys.readouterr().out
    assert "PUBLIC" in out and "HIDDEN" in out and "TRACE (list_terms_top5)" in out and "period 6" in out
    assert cli.main(["season-show", "--seed", "2", "--player", "nobody"]) == 2
    assert cli.main(["season-baselines", "--n", "3", "--seed", "0"]) == 0
    out = capsys.readouterr().out
    assert "list_terms_top5" in out and "fee_farmer" in out


def test_frozen_environments_unchanged_by_season_import():
    """Importing and playing the season leaves one-deal and the shelf generating the same scenarios."""
    from one_deal.scenario import generate as od_generate
    from one_deal.shelf.scenario import generate as shelf_generate
    before = (od_generate(7), shelf_generate(0).products)
    from one_deal.season.baselines import simple_haggler
    from one_deal.season.env import SeasonEpisode
    simple_haggler(SeasonEpisode(0))
    assert (od_generate(7), shelf_generate(0).products) == before


def test_regime_draws_are_in_range_and_use_their_own_stream():
    import dataclasses
    for seed in range(40):
        s = generate(seed)
        assert S.REGIME_MEMORY[0] <= s.memory_strength <= S.REGIME_MEMORY[1]
        assert S.REGIME_HIT_SHARE[0] <= s.hit_share <= S.REGIME_HIT_SHARE[1]
        assert S.REGIME_SIGNAL_SIGMA[0] <= s.signal_sigma <= S.REGIME_SIGNAL_SIGMA[1]
        assert s.hidden()["regime"] == {"memory_strength": s.memory_strength, "hit_share": s.hit_share,
                                        "signal_sigma": s.signal_sigma}
    # all non-launch numbers of a seed come from the main stream, whatever the regime
    a = generate(3)
    assert [p.p for p in a.products] == [p.p for p in generate(3).products]
    assert a.seg_base == generate(3).seg_base


def test_redraw_noise_keeps_everything_but_the_noise():
    s = generate(6)
    t = S.redraw_noise(s, 0)
    assert t.products == s.products and t.search_product == s.search_product and t.seg_base == s.seg_base
    assert t.demand_noise != s.demand_noise and S.redraw_noise(s, 0).demand_noise == t.demand_noise
    assert S.redraw_noise(s, 1).demand_noise != t.demand_noise
    vals = [x for k in range(30) for row in S.redraw_noise(s, k).demand_noise for x in row]
    assert abs(sum(vals) / len(vals) - 1.0) < 0.02


def test_search_slope_of_launches_is_noisier_in_high_signal_sigma_scenarios():
    """A launch's search series drifts off its appeal trend by a hidden per-product amount whose size
    is the scenario's signal_sigma; established products carry none of it."""
    import math

    def slope(row):
        ys = [math.log(max(v, 1)) for v in row]
        xs = list(range(len(ys)))
        mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
        return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sum((x - mx) ** 2 for x in xs)

    lo, hi = [], []
    for seed in range(400):
        s = generate(seed)
        for p in s.products:
            if p.launch:
                resid = slope(s.search_product[s.index(p.pid)]) - math.log(1 + p.trend)
                (lo if s.signal_sigma < 0.25 else hi if s.signal_sigma > 0.45 else []).append(resid)
    sd = lambda v: (sum((x - sum(v) / len(v)) ** 2 for x in v) / len(v)) ** 0.5  # noqa: E731
    assert sd(hi) > 1.5 * sd(lo)
