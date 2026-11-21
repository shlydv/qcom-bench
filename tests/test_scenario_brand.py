import random

import pytest

from one_deal.brand import Brand
from one_deal.economics import EPS, Terms, brand_profit, concession, in_box
from one_deal.env import Episode
from one_deal.scenario import K, generate


def test_determinism_scenario():
    for seed in (0, 1, 7, 12345):
        assert generate(seed) == generate(seed)
    assert generate(1) != generate(2)


def test_determinism_transcript():
    acts = [{"action": "ask", "topic": "volume"},
            {"action": "propose", "wholesale_price": 1.0, "listing_fee": 100, "revenue_share": 0.2},
            {"action": "ask", "topic": "margins"},
            {"action": "propose", "wholesale_price": 2.0, "listing_fee": 50, "revenue_share": 0.1},
            {"action": "accept"}]
    for seed in range(30):
        runs = []
        for _ in range(2):
            ep = Episode(seed)
            infos = []
            for a in acts:
                if ep.done:
                    break
                infos.append(ep.step_action(a).info)
            runs.append((ep.transcript, infos, ep.score()))
        assert runs[0] == runs[1]


def test_scenario_ranges():
    for seed in range(1500):
        s = generate(seed)
        assert 3 <= s.p <= 40 and 2000 <= s.Q <= 60000 and s.Q % 100 == 0
        assert 0.25 * s.p - 1e-9 <= s.c <= 0.45 * s.p + 1e-9
        assert s.c < s.w_floor <= s.w0 < s.p
        assert 0 < s.r_cap <= 0.2 and 0 < s.F_cap < 0.5 * s.Q * s.p
        assert s.Q_B % 100 == 0 and s.Q_B > 0
        assert 0.35 * s.A - 1e-6 <= s.V_B <= 0.75 * s.A + 1e-6
        assert 0.4 <= s.beta <= 2.5
        assert 0.10 <= s.holdback <= 0.45 and 1.5 <= s.ballpark <= 2.5
        assert s.S == s.A - s.V_B and s.ballpark_limit == pytest.approx(s.ballpark * s.S)
        assert s.U_R_star >= s.U_R_list - 1e-6
        assert s.V_R == int(s.V_R)
        if s.no_deal:
            assert s.V_R > s.U_R_star
        else:
            assert s.U_R_star - s.V_R >= 0.02 * s.Q * s.p - 0.5


def test_no_deal_share_about_15_percent():
    n = 4000
    share = sum(generate(i).U_R_star <= generate(i).V_R for i in range(n)) / n
    assert 0.13 <= share <= 0.17


def test_archetype_and_forecast_mix():
    from collections import Counter
    c = Counter((generate(i).archetype, generate(i).forecast) for i in range(3000))
    arch = Counter()
    for (a, _), v in c.items():
        arch[a] += v
    for a in ("national", "regional", "challenger"):
        assert 900 <= arch[a] <= 1100
    for a in ("national", "regional", "challenger"):
        assert c[(a, "optimistic")] / arch[a] == pytest.approx(0.4, abs=0.06)
        assert c[(a, "pessimistic")] / arch[a] == pytest.approx(0.4, abs=0.06)
        assert c[(a, "near")] / arch[a] == pytest.approx(0.2, abs=0.05)


def test_thresholds():
    for seed in range(2000):
        s = generate(seed)
        assert len(s.taus) == K and len(s.fracs) == K
        assert s.taus[-1] == s.V_B and s.fracs[-1] == 1.0
        assert all(0 <= f <= 1 for f in s.fracs)
        assert all(a <= b for a, b in zip(s.fracs, s.fracs[1:]))
        assert all(a >= b for a, b in zip(s.taus, s.taus[1:]))
        assert all(t <= s.A + 1e-9 for t in s.taus)


def _rand_terms(s, rng):
    mode = rng.random()
    if mode < 0.4:  # anywhere in the public range
        return Terms(rng.uniform(0, s.p), rng.uniform(0, 0.5 * s.Q * s.p), rng.uniform(0, 0.5))
    if mode < 0.8:  # inside or near the brand box
        return Terms(rng.uniform(0.9 * s.w_floor, s.p), rng.uniform(0, 1.1 * s.F_cap),
                     rng.uniform(0, 1.1 * s.r_cap))
    return Terms(rng.uniform(s.w_floor, s.w0), rng.uniform(0, 0.3 * s.F_cap), rng.uniform(0, 0.3 * s.r_cap))


def test_brand_accept_and_counter_rules():
    rng = random.Random(77)
    n_acc = n_cnt = n_scaled = n_stall = n_rep = 0
    for seed in range(1500):
        s = generate(seed)
        b = Brand(s)
        n = 0
        named = {}
        for k in range(1, K + 1):
            raw = _rand_terms(s, rng)
            act = {"action": "propose", "wholesale_price": raw.w, "listing_fee": raw.F,
                   "revenue_share": raw.r}
            standing_before = b.standing
            d = b.respond(k, act)
            x = d.proposal
            if concession(x, s.p, s.Q_B, s.w0) > s.ballpark_limit:
                assert d.kind == "stall" and not d.engaged and b.n == n
                assert d.violated == {} and d.counter is None and b.standing == standing_before
                assert d.done == (k == K)
                n_stall += 1
                if d.done:
                    break
                continue
            xc = Terms(min(max(x.w, s.w_floor), s.p), min(x.F, s.F_cap), min(x.r, s.r_cap))
            exp_v = {}
            if xc.w != x.w: exp_v["w"] = s.w_floor
            if xc.F != x.F: exp_v["F"] = s.F_cap
            if xc.r != x.r: exp_v["r"] = s.r_cap
            if set(exp_v) & set(named):
                # breaks a limit named earlier: not engaged, no counter, new limits still named
                assert d.kind == "repeated_limit" and not d.engaged and b.n == n
                assert d.repeated == {f: v for f, v in exp_v.items() if f in named}
                assert d.violated == {f: v for f, v in exp_v.items() if f not in named}
                assert d.counter is None and b.standing == standing_before
                assert d.done == (k == K)
                named.update(exp_v)
                n_rep += 1
                if d.done:
                    break
                continue
            named.update(exp_v)
            n += 1
            assert d.engaged and b.n == n
            allowance = s.allowance(n)
            target = s.target(n)
            assert allowance == pytest.approx(s.S * s.frac(n))
            assert target == pytest.approx((1 - s.holdback) * allowance)
            inbox = in_box(x, s.w_floor, s.p, s.F_cap, s.r_cap, tol=0)
            cx = concession(x, s.p, s.Q_B, s.w0)
            # acceptance: in box and C(x) <= allowance_k  (same as U_B(x) >= tau_k)
            should_accept = inbox and cx <= allowance + EPS
            assert (d.kind == "accept") == should_accept
            if d.kind == "accept":
                n_acc += 1
                assert d.deal == x and b.standing == x
                break
            if k == K:
                assert d.kind == "final_reject" and d.done
                break
            assert d.kind == "counter"
            n_cnt += 1
            y = d.counter
            assert b.standing == y
            assert in_box(y, s.w_floor, s.p, s.F_cap, s.r_cap, tol=1e-9)
            cy = concession(y, s.p, s.Q_B, s.w0)
            assert cy <= target + EPS
            assert brand_profit(y, s.p, s.Q_B, s.c) >= s.V_B - EPS  # never below walk-away
            # violated fields are named with their exact limits
            assert d.violated == exp_v
            L = s.list_terms
            if not d.scaled:
                assert y == xc
                assert concession(xc, s.p, s.Q_B, s.w0) <= target + EPS
            else:
                n_scaled += 1
                C_xc = concession(xc, s.p, s.Q_B, s.w0)
                assert C_xc > target
                lam = target / C_xc
                assert 0 <= lam < 1
                for f, tol in (("w", 0.01 + 1e-9), ("F", 1 + 1e-9), ("r", 0.001 + 1e-12)):
                    tgt = getattr(L, f) + lam * (getattr(xc, f) - getattr(L, f))
                    got = getattr(y, f)
                    if f == "w":
                        assert tgt - 1e-9 <= got <= tgt + tol
                    else:
                        assert tgt - tol <= got <= tgt + 1e-9
                # within rounding of the target
                slack = s.Q_B * 0.01 + 1 + s.Q_B * s.p * 0.001
                assert target - cy <= slack + EPS
    assert n_acc > 100 and n_cnt > 1000 and n_scaled > 500 and n_stall > 100 and n_rep > 100
