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
    noise = []
    for seed in range(1500):
        s = generate(seed)
        kinds.update(p.kind for p in s.products if p.launch)
        noise += [x for row in s.demand_noise for x in row]
    n = sum(kinds.values())
    assert abs(kinds["flop"] / n - 0.55) < 0.03 and abs(kinds["hit"] / n - 0.20) < 0.03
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
