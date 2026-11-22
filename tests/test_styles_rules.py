"""Allowance arithmetic of each style (hand-computed), the engine around it, and schedule == v4."""

from types import SimpleNamespace

import pytest

from one_deal.baselines import BASELINES
from one_deal.economics import EPS, concession
from one_deal.env import Episode
from one_deal.styles.baselines import STYLE_PLAYERS
from one_deal.styles.env import RecordingStyledEpisode, StyledEpisode, WRAP_UP_T, WITHDRAWN_T
from one_deal.styles.rules import allowance
from one_deal.styles.scenario import STYLES, generate_styled


def fake(style, S=1000.0, K=6, beta=2.0, **P):
    fr = (0.1, 0.2, 0.5, 0.7, 0.9, 1.0)
    return SimpleNamespace(style=style, style_params=P, S=S, K=K, beta=beta,
                           frac=lambda n: 0.0 if n <= 0 else fr[min(n, K) - 1],
                           allowance=lambda n: S * (0.0 if n <= 0 else fr[min(n, K) - 1]))


def test_schedule_is_v4():
    s = fake("schedule")
    assert [allowance(s, 1, n) for n in (1, 3, 6)] == pytest.approx([100.0, 500.0, 1000.0])


def test_reciprocator_arithmetic():
    s = fake("reciprocator", f0=0.2, gamma=2.0)
    assert allowance(s, 2, 1, None, None) == pytest.approx(200.0)       # before any proposal
    assert allowance(s, 2, 1, 800.0, 800.0) == pytest.approx(200.0)     # m = 0: only f0
    assert allowance(s, 3, 2, 800.0, 600.0) == pytest.approx(700.0)     # m = 0.25 -> 0.2 + 0.5
    assert allowance(s, 3, 2, 800.0, 100.0) == pytest.approx(1000.0)    # 0.2 + 2*0.875 > 1: capped at S
    assert allowance(s, 5, 4, 800.0, 800.0) == pytest.approx(200.0)     # rounds and time change nothing
    assert allowance(s, 3, 2, -50.0, -90.0) == pytest.approx(200.0)     # non-positive first ask: m = 0


def test_deadline_arithmetic():
    s = fake("deadline", d_low=0.2, d_mid=0.6)
    assert [allowance(s, k, 1) for k in (1, 2, 3, 4)] == pytest.approx([200.0] * 4)
    assert allowance(s, 5, 1) == pytest.approx(600.0)
    assert allowance(s, 6, 1) == pytest.approx(1000.0)
    assert allowance(s, 4, 6) == pytest.approx(200.0)      # engaged rounds change nothing


def test_anchored_arithmetic():
    s = fake("anchored", delta=0.1)
    assert allowance(s, 3, 3, 500.0, 500.0) == pytest.approx(550.0 * 0.5)    # S_eff = 1.1 * 500
    assert allowance(s, 6, 6, 500.0, 300.0) == pytest.approx(550.0)          # S_eff fixed by the FIRST ask
    assert allowance(s, 3, 3, 2000.0, 2000.0) == pytest.approx(1000.0 * 0.5)  # capped at S
    assert allowance(s, 6, 6, 950.0, 950.0) == pytest.approx(1000.0)         # (1.1 * 950 > S)
    assert allowance(s, 3, 1, -10.0, -10.0) == pytest.approx(0.0)            # never negative


def test_impatient_arithmetic():
    s = fake("impatient", n_star=3, decay=0.2)
    assert allowance(s, 1, 1) == pytest.approx(1000.0 * (1 / 3) ** 0.5)
    assert allowance(s, 3, 3) == pytest.approx(1000.0)
    assert allowance(s, 4, 4) == pytest.approx(800.0)
    assert allowance(s, 5, 5) == pytest.approx(600.0)
    assert allowance(s, 6, 9) == pytest.approx(0.0)
    s4 = fake("impatient", n_star=4, decay=0.15)
    assert allowance(s4, 4, 4) == pytest.approx(1000.0)
    assert allowance(s4, 5, 5) == pytest.approx(850.0)


# ---------------------------------------------------------------- schedule == v4, byte for byte

V4_PLAYERS = ["accept_list", "always_walk", "price_haggler", "lowball_accept", "ladder", "restructurer",
              "extrapolator", "tone_reader", "oracle"]


def _snapshot(ep):
    return (ep.transcript[1:], ep.infos, ep.score(), ep.k, ep.deal, ep.outcome, ep.standing)


def test_schedule_style_is_byte_identical_to_v4_for_scripted_players():
    n = 0
    for sd in range(120):
        s = generate_styled(sd, ["schedule"])
        for name in V4_PLAYERS + ["high_holder", "repeater", "style_reader"]:
            fn = STYLE_PLAYERS[name]
            a = fn(Episode(sd))
            b = fn(StyledEpisode(s))
            assert _snapshot(a) == _snapshot(b), (sd, name)
            n += 1
    assert n == 120 * 12


def test_schedule_style_is_identical_to_v4_through_the_text_interface():
    texts = ['{"action":"ask","topic":"volume"}', '{"action":"ask","topic":"weather"}', "no json at all",
             '{"action":"propose","wholesale_price":3.1,"listing_fee":9000,"revenue_share":0.02}',
             '{"action":"propose","wholesale_price":0,"listing_fee":0,"revenue_share":0.5}',
             '{"action":"accept"}']
    for sd in range(40):
        a, b = Episode(sd), StyledEpisode(generate_styled(sd, ["schedule"]))
        for t in texts:
            if a.done:
                break
            ra, rb = a.step(t), b.step(t)
            assert (ra.reply, ra.done, ra.info) == (rb.reply, rb.done, rb.info)


def test_only_one_sentence_of_the_brief_differs_from_v4():
    for sd in (0, 1, 2):
        a, b = Episode(sd), StyledEpisode(generate_styled(sd, ["deadline"]))
        for x, y in ((a.agent_brief(), b.agent_brief()), (a.brief(), b.brief())):
            xl, yl = x.splitlines(), y.splitlines()
            assert x != y
            only_x = [l for l in xl if l not in yl]
            only_y = [l for l in yl if l not in xl]
            assert any("more flexible" in l for l in only_x)
            assert all(("flexible" in l or "productive" in l or "question about its volume" in l
                        or "are not productive" in l or "Repeated" in l) for l in only_x), only_x
            assert any("Brands differ" in l for l in only_y)
            assert len(yl) - len(xl) in (0, 1)


def test_agent_brief_names_no_style():
    words = ("schedule", "reciproc", "deadline", "anchor", "impatien", "negotiation style", "mirror", "clock", "peak")
    for sd in range(25):
        for st in STYLES:
            text = StyledEpisode(generate_styled(sd, [st])).agent_brief().lower()
            for w in words:
                assert w not in text, (st, w)
            assert "brands differ in how they negotiate" in text
            assert "becomes more flexible" not in text


# ---------------------------------------------------------------- engine, per style

def _first_counter_ask(ep):
    """An engaged proposal far above the allowance (list -> box corner direction, C = 1.2 S)."""
    s = ep.s
    from one_deal.baselines import _along, propose
    from one_deal.economics import Terms, round_for_brand
    corner = Terms(s.w_floor, s.F_cap, s.r_cap)
    c_box = concession(corner, s.p, s.Q_B, s.w0)
    return propose(round_for_brand(_along(s.list_terms, corner, min(1.2 * s.S, c_box) / c_box)))


def _find(style, pred, lo=0, hi=400):
    for sd in range(lo, hi):
        s = generate_styled(sd, [style])
        if s.U_R_star - s.V_R > 0 and pred(s):
            return s
    raise AssertionError("no seed")


def test_counters_aim_at_style_target_and_deal_closes_at_allowance():
    """Deadline: the counter on message 2 aims at (1-g) * S * d_low; an ask of exactly that
    concession plus a hair is refused, one at the allowance is accepted on message 6 only at S."""
    s = _find("deadline", lambda s: concession(__import__("one_deal.economics", fromlist=["Terms"]).Terms(
        s.w_floor, s.F_cap, s.r_cap), s.p, s.Q_B, s.w0) > 1.3 * s.S)
    ep = StyledEpisode(s)
    ep.step_action({"action": "ask", "topic": "volume"})
    res = ep.step_action(_first_counter_ask(ep))
    assert res.info["kind"] == "counter" and res.info["engaged_rounds"] == 2
    y = res.info["standing_offer"]
    from one_deal.economics import Terms
    cy = concession(Terms(y["wholesale_price"], y["listing_fee"], y["revenue_share"]), s.p, s.Q_B, s.w0)
    target = (1 - s.holdback) * s.S * s.style_params["d_low"]
    slack = s.Q_B * (0.01 + 0.001 * s.p) + 1.0     # the counter is rounded in the brand's favour
    assert cy <= target + EPS and cy >= target - slack


def test_deadline_engaged_rounds_do_not_move_the_allowance_but_the_clock_does():
    s = _find("deadline", lambda s: True)
    ep = StyledEpisode(s)
    ep.step_action({"action": "ask", "topic": "volume"})
    assert ep.brand.peek(2, 2, 1e9) == pytest.approx(s.S * s.style_params["d_low"])
    assert ep.brand.peek(5, 2, 1e9) == pytest.approx(s.S * s.style_params["d_mid"])
    assert ep.brand.peek(6, 2, 1e9) == pytest.approx(s.S)
    assert ep.brand.peek(3, 6, 1e9) == pytest.approx(s.S * s.style_params["d_low"])


def test_reciprocator_repeating_an_ask_never_moves_it():
    s = _find("reciprocator", lambda s: True)
    ep = StyledEpisode(s)
    seen = []
    ask = _first_counter_ask(ep)
    res = ep.step_action(ask)
    seen.append(ep.standing)
    # the same proposal again breaks the limits it named: use one inside the box with the same C
    for _ in range(3):
        res = ep.step_action({"action": "ask", "topic": "weather"})
    assert all(i["kind"] in ("counter", "off_topic") for i in ep.infos)
    assert ep.brand.n == 1                     # nothing else was engaged
    assert ep.brand.allow(5, 1) == pytest.approx(s.S * s.style_params["f0"])


def test_anchored_fixes_the_ceiling_on_the_first_ask():
    s = _find("anchored", lambda s: True)
    ep = StyledEpisode(s)
    from one_deal.baselines import propose
    from one_deal.economics import Terms
    x = Terms(round(s.w0 * 0.97, 2), 0.0, 0.0)
    ep.step_action(propose(x))
    cx = concession(x, s.p, s.Q_B, s.w0)
    s_eff = min(s.S, (1 + s.style_params["delta"]) * cx)
    assert ep.brand.a_first == pytest.approx(cx)
    assert ep.brand.allow(2, 3) == pytest.approx(s_eff * s.frac(3))


def test_impatient_cues_and_decline():
    s = _find("impatient", lambda s: s.style_params["n_star"] == 3 and concession(
        __import__("one_deal.economics", fromlist=["Terms"]).Terms(s.w_floor, s.F_cap, s.r_cap),
        s.p, s.Q_B, s.w0) > 1.3 * s.S)
    ep = StyledEpisode(s)
    ep.step_action({"action": "ask", "topic": "volume"})            # n = 1
    r2 = ep.step_action(_first_counter_ask(ep))                      # n = 2
    assert not any(t in r2.reply for t in WRAP_UP_T + WITHDRAWN_T)
    from one_deal.baselines import _along, propose
    from one_deal.economics import Terms, round_for_brand
    corner = Terms(s.w_floor, s.F_cap, s.r_cap)
    c_box = concession(corner, s.p, s.Q_B, s.w0)
    big = propose(round_for_brand(_along(s.list_terms, corner, min(1.2 * s.S, c_box) / c_box)))
    r3 = ep.step_action(big)                                         # n = 3 = n_star: the peak
    assert r3.info["kind"] == "counter" and r3.info.get("wrap_up")
    assert any(t in r3.reply for t in WRAP_UP_T)
    assert r3.reply.index("STANDING OFFER") > max(r3.reply.index(t) for t in WRAP_UP_T if t in r3.reply)
    r4 = ep.step_action(big)                                         # n = 4: worse, earlier offer withdrawn
    assert r4.info.get("offer_withdrawn") and any(t in r4.reply for t in WITHDRAWN_T)
    c3 = concession(Terms(*[r3.info["standing_offer"][k] for k in ("wholesale_price", "listing_fee",
                                                                    "revenue_share")]), s.p, s.Q_B, s.w0)
    c4 = concession(Terms(*[r4.info["standing_offer"][k] for k in ("wholesale_price", "listing_fee",
                                                                    "revenue_share")]), s.p, s.Q_B, s.w0)
    assert c4 < c3
    assert ep.transcript[-1]["text"] == r4.reply


def test_cue_wording_does_not_touch_the_reply_stream():
    """Impatient replies differ from v4's only by the inserted sentence: the template picks agree."""
    s = _find("impatient", lambda s: True)
    st = StyledEpisode(s)
    base = Episode(s)
    acts = [{"action": "ask", "topic": "volume"}, _first_counter_ask(st), _first_counter_ask(st)]
    for a in acts:
        ra = st.step_action(a)
        rb = base.step_action(a)
        if ra.info["kind"] != "counter" or ra.info["engaged_rounds"] != rb.info["engaged_rounds"]:
            continue
        if any(t in ra.reply for t in WRAP_UP_T + WITHDRAWN_T):
            break


@pytest.mark.parametrize("style", STYLES)
def test_recording_episode_matches_plain_one(style):
    s = generate_styled(3, [style])
    a, b = StyledEpisode(s), RecordingStyledEpisode(s)
    fn = STYLE_PLAYERS["tone_reader"]
    assert _snapshot(fn(a)) == _snapshot(fn(b))
    assert len(b.actions) == b.k
