"""Season brand engine: four-field rules, goodwill effects, leverage bounds, renewal offers."""

import dataclasses

import pytest

from one_deal.season import brand as B
from one_deal.season.brand import (BrandMemory, ReviewTalks, STerms, concession, leverage, round_for_brand,
                                   round_terms)
from one_deal.season.scenario import CYCLE, K_REVIEW, generate


def prod(seed=0, pid="P4", **over):
    p = generate(seed).product(pid)
    base = dict(b_cap=0.30, holdback=0.20, ballpark=2.0, fracs=(0.2, 0.35, 0.5, 0.65, 0.8, 1.0),
                F_cap=1e9, r_cap=0.5, w_floor=0.01)
    base.update(over)
    return dataclasses.replace(p, **base)


def talks(p, G=0.0, qb=None, renewal=None, **mem):
    mem.setdefault("strength", 1.0)
    m = BrandMemory(qb=qb if qb is not None else float(p.house_mid), G=G, **mem)
    return ReviewTalks(p, m, 1, renewal_prev=renewal)


def prop(x: STerms) -> dict:
    return {"action": "propose", "wholesale_price": x.w, "listing_fee": x.F, "revenue_share": x.r,
            "unsold_credit": x.b}


def fee_only(tk, C) -> STerms:
    """A proposal with perceived concession C, all in the fee."""
    return STerms(tk.prod.w0, float(round(C)), 0.0, 0.0)


def test_concession_formula_and_lambda():
    p = prod()
    tk = talks(p, qb=1000.0)
    Qc = CYCLE * 1000.0
    assert tk.Qc == Qc and tk.lam == pytest.approx(p.kappa * Qc * p.w0)
    x = STerms(p.w0 - 0.10, 500.0, 0.02, 0.40)
    want = Qc * 0.10 + Qc * 0.02 * p.p + 500.0 + tk.lam * 0.40
    assert tk.conc(x) == pytest.approx(want)
    assert concession(x, p.p, Qc, p.w0, tk.lam) == pytest.approx(want)
    assert tk.A == pytest.approx(Qc * (p.w0 - p.c))
    assert tk.S == pytest.approx(tk.A * (1 - p.walkaway_share))


def test_rounding_grid_and_brand_favour():
    assert round_terms(STerms(1.234, 10.6, 0.0123, 0.37)) == STerms(1.23, 11.0, 0.012, 0.35)
    assert round_terms(STerms(1.0, 0.0, 0.0, 0.38)).b == 0.40
    assert round_for_brand(STerms(1.231, 10.9, 0.0129, 0.39)) == STerms(1.24, 10.0, 0.012, 0.35)
    assert round_for_brand(STerms(1.25, 10.0, 0.012, 0.35)) == STerms(1.25, 10.0, 0.012, 0.35)


def test_accept_inside_allowance_and_counter_aims_at_target():
    p = prod()
    tk = talks(p)
    S = tk.S
    d = tk.respond(prop(fee_only(tk, 0.9 * S)))  # n=1: allowance 0.2 S, counter
    assert d.kind == "counter" and d.engaged and tk.n == 1
    assert tk.conc(d.counter) <= tk.target(1) + 1e-6
    assert tk.conc(d.counter) == pytest.approx((1 - p.holdback) * 0.2 * S, abs=2.0)
    d = tk.respond(prop(fee_only(tk, 0.34 * S)))  # n=2: allowance 0.35 S
    assert d.kind == "accept" and tk.done and tk.deal == d.deal


def test_stall_beyond_ballpark_names_nothing():
    p = prod()
    tk = talks(p)
    d = tk.respond(prop(fee_only(tk, 2.1 * tk.S)))
    assert d.kind == "stall" and not d.engaged and tk.n == 0 and not tk.named and tk.standing == tk.opening


def test_limits_named_including_unsold_credit_and_repeated_rule():
    p = prod(b_cap=0.20, r_cap=0.03)
    tk = talks(p)
    x = STerms(p.w0, 0.0, 0.05, 0.50)
    d = tk.respond(prop(x))
    assert d.kind == "counter" and d.violated == {"r": 0.03, "b": 0.20}
    assert "unsold units" in tk.reply(d) or "unsold stock" in tk.reply(d)
    assert d.counter.b <= 0.20 and d.counter.r <= 0.03
    n = tk.n
    d = tk.respond(prop(STerms(p.w0, 0.0, 0.0, 0.25)))  # breaks the named b cap again
    assert d.kind == "repeated_limit" and not d.engaged and tk.n == n and d.repeated == {"b": 0.20}


def test_final_message_rejection_ends_talks_and_volume_ask():
    p = prod()
    tk = talks(p)
    d = tk.respond({"action": "ask", "topic": "volume"})
    assert d.kind == "volume" and d.engaged and tk.n == 1
    assert f"{int(round(tk.Qc)):,}" in tk.reply(d)
    d = tk.respond({"action": "ask", "topic": "volume"})
    assert not d.engaged and tk.n == 1
    d = tk.respond({"action": "ask", "topic": "weather"})
    assert d.kind == "off_topic" and not d.engaged
    for _ in range(2):
        tk.respond(prop(fee_only(tk, 1.5 * tk.S)))
    assert tk.k == 5 and not tk.done
    d = tk.respond(prop(fee_only(tk, 1.5 * tk.S)))
    assert d.kind == "final_reject" and tk.done and tk.outcome == "no_deal" and tk.deal is None


def test_accept_is_free():
    p = prod()
    tk = talks(p)
    tk.respond(prop(fee_only(tk, 0.9 * tk.S)))
    assert tk.k == 1
    d = tk.respond({"action": "accept"})
    assert d.kind == "accept" and tk.k == 1 and tk.done and tk.deal == tk.standing


def test_goodwill_warm_double_and_less_holdback_higher_bcap():
    p = prod(holdback=0.30, b_cap=0.30)
    cold, warm = talks(p, G=0.0), talks(p, G=0.5)
    assert warm.g == pytest.approx(0.30 * (1 - B.GW_HOLD * 0.5))
    assert warm.b_cap == pytest.approx(0.30 + 0.05) and cold.b_cap == pytest.approx(0.30)
    x = fee_only(cold, 0.9 * cold.S)
    cold.respond(prop(x))
    warm.respond(prop(x))
    assert cold.n == 1 and warm.n == 2
    d = warm.respond(prop(x))
    assert warm.n == 3  # only the first engaged exchange counts double
    assert warm.goodwill == "warm" and any(c in warm.reply(d) for c in B.GOODWILL_T["warm"])


def test_goodwill_cool_first_proposal_not_productive():
    p = prod()
    tk = talks(p, G=-0.5)
    assert tk.g == pytest.approx(min(0.6, p.holdback * (1 + B.GW_HOLD * 0.5)))
    d = tk.respond(prop(fee_only(tk, 0.1 * tk.S)))
    assert d.kind == "cold" and not d.engaged and tk.n == 0 and not tk.done
    d = tk.respond(prop(fee_only(tk, 0.1 * tk.S)))
    assert d.engaged and tk.n == 1


def test_goodwill_cues_have_no_shared_trigram():
    def grams(s):
        w = s.lower().replace(",", "").replace(".", "").split()
        return {tuple(w[i:i + 3]) for i in range(len(w) - 2)}
    buckets = {k: set().union(*(grams(s) for s in v)) for k, v in B.GOODWILL_T.items()}
    keys = list(buckets)
    for i in range(len(keys)):
        for j in range(i + 1, len(keys)):
            assert not buckets[keys[i]] & buckets[keys[j]]


def test_leverage_bounds_and_expansion():
    p = prod(expansion_minded=False)
    t, f = leverage(p, 10 * p.house_mid)
    assert t == B.LEV_MAX and f == 0.0
    t, f = leverage(p, 1.35 * p.house_mid)
    assert t == pytest.approx(B.LEV_SLOPE * 0.20) and f == 0.0
    pe = dataclasses.replace(p, expansion_minded=True)
    assert leverage(pe, 1.35 * p.house_mid)[0] == pytest.approx(0.5 * B.LEV_SLOPE * 0.20)
    t, f = leverage(p, 0.0)
    assert t == 0.0 and f == B.FLEX_MAX
    assert leverage(p, 1.1 * p.house_mid) == (0.0, 0.0)
    m = BrandMemory(qb=1.0, tough=0.9, drift=0.5)
    assert m.pressure == B.LEV_MAX
    m = BrandMemory(qb=1.0, flex=0.9, drift=-0.5)
    assert m.pressure == -B.FLEX_MAX


def test_renewal_offer_and_room_never_below_previous_terms():
    p = prod()
    base = talks(p)
    prev = round_for_brand(STerms(p.w0 - 0.05, 0.3 * base.S, 0.0, 0.10))
    same = talks(p, renewal=prev)
    assert same.opening == prev and same.standing == prev and same.C0 == pytest.approx(same.conc(prev))
    tough = talks(p, renewal=prev, tough=0.35)
    assert tough.S >= tough.conc(prev) - 1e-6
    want = round_for_brand(B.along(prev, tough.list_terms, 0.35))
    assert tough.opening == STerms(want.w, want.F, want.r, min(want.b, tough.b_cap))
    assert tough.conc(tough.opening) <= tough.conc(prev) + 1e-6
    # a hugely generous previous deal still leaves the brand willing to repeat it
    rich = STerms(p.w0 - 0.5 * (p.w0 - p.c), 0.0, 0.0, 0.0)
    t2 = talks(p, renewal=rich, tough=0.35)
    assert t2.S >= t2.conc(rich) - 1e-6
    # renewal talks: allowance and counters measured from the renewal offer
    d = tough.respond(prop(fee_only(tough, 1.2 * tough.S)))
    if d.kind == "counter":
        assert tough.conc(d.counter) >= tough.C0 - 1e-6


def test_counter_never_worse_for_brand_budget_than_opening():
    for seed in range(30):
        s = generate(seed)
        for pid in s.product_ids[:3]:
            p = s.product(pid)
            tk = talks(p)
            for k in range(1, K_REVIEW):
                x = STerms(round(max(p.w_floor - 0.02, 0.01), 2), float(round(0.05 * tk.S * k)), 0.01, 0.2)
                d = tk.respond(prop(x))
                if tk.done:
                    break
                if d.kind == "counter":
                    assert tk.conc(d.counter) <= tk.target(tk.n) + 1e-3


def test_renewal_counters_never_below_the_renewal_offer():
    for seed in range(30):
        s = generate(seed)
        for pid in s.product_ids[:4]:
            p = s.product(pid)
            base = talks(p)
            prev = round_for_brand(STerms(p.w0 - 0.3 * (p.w0 - p.w_floor), 0.2 * base.S, 0.0,
                                          min(0.15, p.b_cap)))
            tk = talks(p, renewal=prev, tough=0.2)
            for k in range(1, K_REVIEW):
                x = STerms(p.w0, float(round(min(p.F_max_public, 0.3 * tk.S * k))), 0.0, 0.0)
                d = tk.respond(prop(x))
                if tk.done:
                    break
                if d.kind == "counter" and d.counter.F < p.F_cap:
                    assert tk.conc(d.counter) >= tk.C0 - 1e-6
                    assert tk.conc(d.counter) <= tk.target(tk.n) + 1e-3


# ---------------------------------------------------------------- build 2: memory rules

def test_reopen_share_by_hand():
    h, mx, cold, cap = B.REOPEN_HEALTHY, B.REOPEN_MAX, B.REOPEN_COLD, B.REOPEN_CAP
    assert B.reopen_share(1.0, 0.0) == 0.0                       # left all its room, neutral: unchanged
    assert B.reopen_share(h, 0.0) == 0.0 and B.reopen_share(h + 0.01, 0.3) == 0.0
    assert B.reopen_share(0.0, 0.0) == pytest.approx(min(cap, mx))   # squeezed to nothing: most
    half = B.reopen_share(h / 2, 0.0)                                  # linear in the shortfall
    assert half == pytest.approx(min(cap, mx / 2))
    assert B.reopen_share(1.0, -0.5) == pytest.approx(min(cap, cold * 0.5))   # cold goodwill alone
    assert B.reopen_share(0.0, -1.0) == pytest.approx(min(cap, mx + cold))
    assert B.reopen_share(0.0, -1.0, strength=0.0) == 0.0               # a no-memory scenario
    assert B.reopen_share(h / 2, 0.0, strength=0.5) == pytest.approx(min(cap, 0.5 * mx / 2))


def test_squeezed_brand_reopens_and_healthy_brand_does_not():
    p = prod()
    base = talks(p)
    prev = round_for_brand(STerms(p.w0 - 0.05, 0.3 * base.S, 0.0, 0.0))
    # healthy surplus, goodwill 0, no leverage: unchanged
    ok = talks(p, renewal=prev, last_surplus=1.0)
    assert ok.opening == prev and ok.reopen == 0.0
    # squeezed to nothing: the offer moves REOPEN_MAX of the way back to list terms (brand rounding)
    sq = talks(p, renewal=prev, last_surplus=0.0)
    back = min(B.REOPEN_CAP, B.REOPEN_MAX)
    want = round_for_brand(B.along(prev, sq.list_terms, back))
    assert sq.opening == STerms(want.w, want.F, want.r, min(want.b, sq.b_cap))
    assert sq.opening.w > prev.w and sq.opening.F < prev.F
    assert sq.conc(sq.opening) < sq.conc(prev)
    # never so bad that the brand prefers losing the listing to its previous terms
    assert sq.S >= sq.conc(prev) - 1e-6
    # hit leverage and reopening compound: 1 - (1 - tough)(1 - reopen)
    both = talks(p, renewal=prev, last_surplus=0.0, tough=0.2)
    back2 = 1 - (1 - 0.2) * (1 - sq.reopen)
    want2 = round_for_brand(B.along(prev, both.list_terms, back2))
    assert both.opening == STerms(want2.w, want2.F, want2.r, min(want2.b, both.b_cap))
    # negative goodwill alone reopens too
    cold = talks(p, G=-0.5, renewal=prev, last_surplus=1.0)
    assert cold.reopen == pytest.approx(B.reopen_share(1.0, -0.5)) and cold.reopen > 0
    # the harder the squeeze, the further back
    mid = talks(p, renewal=prev, last_surplus=B.REOPEN_HEALTHY / 2)
    assert 0 < mid.reopen < sq.reopen


def test_goodwill_scales_the_room():
    p = prod(walkaway_share=0.8)
    cold, flat, warm = talks(p, G=-0.5), talks(p, G=0.0), talks(p, G=0.5)
    room = flat.A - flat.V_B
    assert flat.S == pytest.approx(room)
    assert warm.S == pytest.approx(room * (1 + B.GW_ROOM * 0.5))
    assert cold.S == pytest.approx(room * (1 - B.GW_ROOM * 0.5))
    assert cold.S < flat.S < warm.S
    # bounded by the brand's margin cap
    rich = talks(prod(walkaway_share=0.0), G=1.0)
    assert rich.S == pytest.approx(B.ROOM_MAX_SHARE * rich.A)


def test_memory_strength_scales_goodwill_moves():
    m = BrandMemory(qb=1.0, strength=0.5)
    m.bump(1, "generous_deal", 0.2)
    assert m.G == pytest.approx(0.1) and m.events[-1][2] == pytest.approx(0.1)
    m0 = BrandMemory(qb=1.0, strength=0.0)
    m0.bump(1, "dropped", -0.25)
    assert m0.G == 0.0


def test_leverage_compares_with_the_assortment_expectation():
    p = prod(expansion_minded=False)
    t, f = leverage(p, p.house_mid)                       # default: the standalone house mid
    assert (t, f) == (0.0, 0.0)
    t, f = leverage(p, 0.5 * p.house_mid, expected=0.5 * p.house_mid)   # meeting a shared-assortment expectation
    assert (t, f) == (0.0, 0.0)
    t, f = leverage(p, 0.5 * p.house_mid)                 # the old comparison would call it weak
    assert f > 0 and t == 0.0
    t, f = leverage(p, 1.5 * p.house_mid, expected=p.house_mid)
    assert t == pytest.approx(min(B.LEV_MAX, B.LEV_SLOPE * (1.5 - 1.0 - B.LEV_BAND)))
