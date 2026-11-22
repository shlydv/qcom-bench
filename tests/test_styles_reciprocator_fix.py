"""Reciprocator: a_min counts only proposals that break no limit, so movement cannot be faked."""

import statistics

import pytest

import one_deal.styles.brand as brand_mod
from one_deal.baselines import propose
from one_deal.economics import Terms, concession
from one_deal.styles.baselines import STYLE_PLAYERS
from one_deal.styles.env import StyledEpisode
from one_deal.styles.oracle import perfect
from one_deal.styles.scenario import generate_styled


def _seed(pred, hi=600):
    for sd in range(hi):
        s = generate_styled(sd, ["reciprocator"])
        if s.U_R_star - s.V_R > 0 and pred(s):
            return s
    raise AssertionError("no seed")


def _open_and_fake(s):
    ep = StyledEpisode(s)
    ep.step_action({"action": "ask", "topic": "volume"})
    from one_deal.baselines import _along
    from one_deal.economics import round_for_brand
    corner = Terms(s.w_floor, s.F_cap, s.r_cap)
    c_box = concession(corner, s.p, s.Q_B, s.w0)
    r1 = ep.step_action(propose(round_for_brand(_along(s.list_terms, corner, min(1.2 * s.S, c_box) / c_box))))
    assert r1.info["kind"] == "counter"
    return ep


def test_limit_breaking_proposal_does_not_lower_a_min():
    s = _seed(lambda s: s.r_cap < 0.2 and s.w0 + 0.21 * s.p <= s.p)
    ep = _open_and_fake(s)
    before = ep.brand.allow(3, ep.brand.n)
    r_min0 = ep.brand.r_min
    assert before == pytest.approx(s.S * s.style_params["f0"])
    fake = Terms(min(s.p, round(s.w0 + 0.21 * s.p, 2)), 0.0, 0.21)      # C <= 0, breaks the r cap
    assert concession(fake, s.p, s.Q_B, s.w0) <= 0.0
    res = ep.step_action(propose(fake))
    assert res.info["kind"] == "counter" and res.info["engaged"] and "r" in res.info["violated"]
    assert ep.brand.r_min == r_min0                                     # did not count
    assert ep.brand.allow(4, ep.brand.n) == pytest.approx(before)       # allowance did not move
    assert ep.brand.peek(4, ep.brand.n + 1, -1e9, in_limit=False) == pytest.approx(before)


def test_in_limit_proposal_with_lower_c_counts_and_has_stakes():
    s = _seed(lambda s: True)
    ep = _open_and_fake(s)
    a1 = ep.brand.a_first
    low = Terms(round(s.w0 - 0.01 * (s.w0 - s.w_floor), 2), 0.0, 0.0)                        # in limits, tiny C: a binding deal
    assert concession(low, s.p, s.Q_B, s.w0) < s.S * s.style_params["f0"]
    res = ep.step_action(propose(low))
    assert res.info["kind"] == "accept" and ep.deal is not None and ep.deal.as_dict() == res.info["deal"]
    # a real step down that is not accepted still counts, and lifts the allowance
    ep2 = _open_and_fake(s)
    f0 = s.style_params["f0"]
    c_mid = 0.9 * a1
    from one_deal.baselines import _along
    corner = Terms(s.w_floor, s.F_cap, s.r_cap)
    c_box = concession(corner, s.p, s.Q_B, s.w0)
    x = _along(s.list_terms, corner, min(1.0, c_mid / c_box))
    x = Terms(round(x.w, 2), float(round(x.F)), round(x.r, 3))
    ep2.step_action(propose(x))
    if not ep2.done and ep2.brand.r_min is not None:
        assert ep2.brand.r_min == pytest.approx(concession(x, s.p, s.Q_B, s.w0))
        assert ep2.brand.allow(4, ep2.brand.n) > s.S * f0


def test_peek_matches_respond_for_in_limit_and_limit_breaking_candidates():
    s = _seed(lambda s: True)
    ep = _open_and_fake(s)
    x = Terms(round(s.w0 - 0.5 * (s.w0 - s.w_floor), 2), 0.0, 0.0)       # inside every limit
    cx = concession(x, s.p, s.Q_B, s.w0)
    k, n = ep.k + 1, ep.brand.n + 1
    want = ep.brand.peek(k, n, cx, in_limit=True)
    ep.step_action(propose(x))
    assert ep.brand.allow(k, n) == pytest.approx(want)


def test_fake_mover_no_longer_gains_from_limit_breaking_proposals():
    sc = {"fake_mover": [], "high_holder": [], "style_reader": []}
    for sd in range(600):
        s = generate_styled(sd, ["reciprocator"])
        for name in sc:
            sc[name].append(STYLE_PLAYERS[name](StyledEpisode(s)).score())
    m = {k: statistics.fmean(v) for k, v in sc.items()}
    # before the fix fake_mover matched style_reader (0.563 vs 0.557) and beat high_holder by 0.25
    assert m["fake_mover"] < m["style_reader"] - 0.15
    assert abs(m["fake_mover"] - m["high_holder"]) < 0.06


def test_perfect_reciprocator_still_reaches_s_with_the_default_reading():
    bad = 0
    for sd in range(500):
        s = generate_styled(sd, ["reciprocator"])
        ep = perfect(StyledEpisode(s))
        assert ep.done
        if s.U_R_star - s.V_R > 0 and ep.score() < 0.995:
            bad += 1
    assert bad == 0


def test_strict_reading_makes_s_unreachable_for_a_third_of_brands(monkeypatch):
    """If a_first also counted in-limit asks only, the box corner caps a_first and m <= 0 whenever the
    corner costs less than about 2 S: why the default counts every engaged proposal for a_first."""
    monkeypatch.setattr(brand_mod, "RECIPROCATOR_FIRST_IN_LIMIT_ONLY", True)
    bad = n = 0
    for sd in range(500):
        s = generate_styled(sd, ["reciprocator"])
        if s.U_R_star - s.V_R <= 0:
            continue
        ep = perfect(StyledEpisode(s))
        n += 1
        bad += (not ep.done) or ep.score() < 0.995
    assert 0.2 * n < bad < 0.45 * n, (bad, n)


def test_other_styles_do_not_use_the_reciprocator_state():
    for st in ("schedule", "deadline", "anchored", "impatient"):
        s = generate_styled(5, [st])
        ep = StyledEpisode(s)
        ep.step_action({"action": "ask", "topic": "volume"})
        ep.step_action(propose(Terms(round(s.w0 * 0.9, 2), 0.0, 0.0)))
        assert ep.brand.a_first is not None
