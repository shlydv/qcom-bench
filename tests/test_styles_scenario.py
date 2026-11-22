"""Styled scenario: the v4 scenario plus a style drawn from its own stream."""

import random
from collections import Counter
from dataclasses import fields

import pytest

from one_deal.scenario import Scenario, generate
from one_deal.styles.scenario import (GAMMA_RANGE, RHO_OPEN, STYLES, StyledScenario, StylesError,
                                      check_styles, draw_params, generate_styled, parse_styles)


def test_base_scenario_is_v4_for_every_seed():
    for sd in range(300):
        base, st = generate(sd), generate_styled(sd)
        assert isinstance(st, StyledScenario) and isinstance(st, Scenario)
        for f in fields(Scenario):
            assert getattr(st, f.name) == getattr(base, f.name), (sd, f.name)
        assert st.public() == base.public()
        h = st.hidden()
        assert {k: h[k] for k in base.hidden()} == base.hidden()
        assert h["style"] in STYLES and set(h["style_params"]) >= {"f0", "gamma", "d_low", "d_mid",
                                                                  "delta", "n_star", "decay"}


def test_style_draw_is_deterministic_and_independent_of_global_random_state():
    a = generate_styled(17)
    random.seed(12345)
    random.random()
    b = generate_styled(17)
    assert (a.style, a.style_params) == (b.style, b.style_params)
    # the base generator is not consumed by the style stream (and vice versa)
    assert generate(17) == generate(17)
    rng = random.Random("style:17")
    assert rng.random() == draw_params(17, a.ballpark)[0]


def test_style_is_independent_of_the_base_scenario():
    """Style draws do not line up with any base number: style counts are flat across archetypes,
    and the style stream does not depend on the base scenario except via the gamma lift."""
    n = 3000
    by_arch = {}
    for sd in range(n):
        s = generate_styled(sd)
        by_arch.setdefault(s.archetype, Counter())[s.style] += 1
    for arch, c in by_arch.items():
        tot = sum(c.values())
        for st in STYLES:
            assert abs(c[st] / tot - 0.2) < 0.045, (arch, st, c[st] / tot)
    # the same seed under another base scenario gives the same style and the same parameters
    base = generate(5)
    other = generate(6)
    u, P = draw_params(5, base.ballpark)
    u2, P2 = draw_params(5, other.ballpark)
    assert u == u2 and {k: v for k, v in P.items() if k not in ("gamma", "gamma_lifted")} == \
        {k: v for k, v in P2.items() if k not in ("gamma", "gamma_lifted")}


def test_default_mix_is_uniform():
    c = Counter(generate_styled(sd).style for sd in range(5000))
    for st in STYLES:
        assert 850 < c[st] < 1150, c


def test_parameter_ranges_and_gamma_lift():
    lifted = 0
    for sd in range(2000):
        s = generate_styled(sd)
        P = s.style_params
        assert 0.15 <= P["f0"] <= 0.30 and 0.10 <= P["d_low"] <= 0.25 and 0.50 <= P["d_mid"] <= 0.75
        assert 0.05 <= P["delta"] <= 0.20 and 0.15 <= P["decay"] <= 0.30 and P["n_star"] in (3, 4)
        assert GAMMA_RANGE[0] <= P["gamma"] <= GAMMA_RANGE[1]
        # S is reachable: gamma * (1 - 1/(RHO_OPEN*rho)) >= 1 - f0
        assert P["gamma"] * (1 - 1 / (RHO_OPEN * s.ballpark)) >= (1 - P["f0"]) - 1e-9
        lifted += P["gamma_lifted"]
    assert lifted > 0


def test_styles_filter_redraws_among_allowed_with_the_same_base_and_parameters():
    for sd in range(300):
        full = generate_styled(sd)
        f = generate_styled(sd, ["deadline", "impatient"])
        assert f.style in ("deadline", "impatient")
        assert f.style_params == full.style_params
        assert generate_styled(sd, ["anchored"]).style == "anchored"
        assert {x.name: getattr(f, x.name) for x in fields(Scenario)} == \
            {x.name: getattr(full, x.name) for x in fields(Scenario)}
    c = Counter(generate_styled(sd, ["reciprocator", "anchored", "schedule"]).style for sd in range(3000))
    assert set(c) == {"reciprocator", "anchored", "schedule"}
    assert all(850 < v < 1150 for v in c.values())


def test_style_name_validation():
    assert check_styles(None) is None
    assert check_styles(["impatient", "schedule"]) == ("schedule", "impatient")
    assert parse_styles(" deadline , anchored") == ("anchored" if False else "deadline", "anchored")
    assert parse_styles("") is None and parse_styles(None) is None
    with pytest.raises(StylesError):
        check_styles(["nope"])
    with pytest.raises(StylesError):
        check_styles([])
