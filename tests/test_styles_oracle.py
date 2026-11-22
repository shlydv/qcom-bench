"""Every style can still reach the best terms at room S: the per-style perfect-information player
replays through the engine at >= 0.995 on a few hundred seeds per style."""

import pytest

from one_deal.styles.env import StyledEpisode
from one_deal.styles.oracle import perfect
from one_deal.styles.scenario import STYLES, generate_styled

N = 500


@pytest.mark.parametrize("style", STYLES)
def test_perfect_player_reaches_s_in_every_style(style):
    bad, deal_inst = [], 0
    for sd in range(N):
        s = generate_styled(sd, [style])
        ep = perfect(StyledEpisode(s))
        assert ep.done, (style, sd)
        sc = ep.score()
        if s.U_R_star - s.V_R > 0:
            deal_inst += 1
            if sc < 0.995:
                bad.append((sd, sc))
        else:
            assert sc == 1.0
    assert deal_inst > 200
    assert not bad, bad[:5]


def test_perfect_player_uses_the_style_specific_clock():
    seen = {}
    for sd in range(200):
        for st in STYLES:
            s = generate_styled(sd, [st])
            if s.U_R_star - s.V_R <= 0:
                continue
            ep = perfect(StyledEpisode(s))
            seen.setdefault(st, set()).add((ep.k, ep.brand.n))
    assert all(k == 6 for k, _ in seen["deadline"])
    # schedule / anchored: six engaged rounds, except where the box corner is cheaper than S and the
    # best terms are already inside an earlier allowance
    for st in ("schedule", "anchored"):
        assert (6, 6) in seen[st] and all(k == n for k, n in seen[st])
    assert all(k == 2 for k, _ in seen["reciprocator"])
    assert {n for _, n in seen["impatient"]} <= {2, 3, 4} and {3, 4} <= {n for _, n in seen["impatient"]}


def test_spec_gamma_alone_cannot_reach_s_for_some_reciprocators():
    """Why gamma's lower end is lifted: with gamma ~ U(1.6, 3.0) as first specified, a share of
    reciprocator brands would stay below S even against the perfect player."""
    import random
    from dataclasses import replace
    failed = tried = 0
    for sd in range(300):
        s = generate_styled(sd, ["reciprocator"])
        if s.U_R_star - s.V_R <= 0:
            continue
        rng = random.Random(f"style:{sd}")
        rng.random(); rng.uniform(0.15, 0.30)
        P = dict(s.style_params)
        P["gamma"] = 1.6 + rng.random() * 1.4
        ep = perfect(StyledEpisode(replace(s, style_params=P)))
        tried += 1
        failed += (not ep.done) or ep.score() < 0.995
    assert 0.05 * tried < failed < 0.30 * tried, (failed, tried)
