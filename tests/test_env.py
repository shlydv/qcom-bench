import json
import math
import random
import re

import pytest

from one_deal.baselines import BASELINES, oracle, restructurer, extrapolator
from one_deal.economics import EPS, Terms, brand_profit, in_box, retailer_profit
from one_deal.env import Episode, EpisodeDone, score_deal
from one_deal.messages import ActionError, extract_last_json, parse_message
from one_deal.scenario import K, generate

P, FMAX = 10.0, 50000.0


def prop(w, F, r, **extra):
    return json.dumps({"action": "propose", "wholesale_price": w, "listing_fee": F,
                       "revenue_share": r, **extra})


# ------------------------------------------------------------------ parser

@pytest.mark.parametrize("text,expected", [
    ('Hi. {"action":"accept"}', {"action": "accept"}),
    ('{"action":"walk_away"}', {"action": "walk_away"}),
    ('first {"action":"accept"} then {"action":"walk_away"}', {"action": "walk_away"}),
    ('Here:\n```json\n{"action": "ask", "topic": "volume"}\n```\nthanks', {"action": "ask", "topic": "volume"}),
    ('```\n' + prop(5.2, 8000, 0.03) + '\n```', {"action": "propose", "wholesale_price": 5.2,
                                                   "listing_fee": 8000.0, "revenue_share": 0.03}),
    ('{"action":"propose","wholesale_price":5,"listing_fee":0,"revenue_share":0,"note":{"x":1}}',
     {"action": "propose", "wholesale_price": 5.0, "listing_fee": 0.0, "revenue_share": 0.0}),
    ('{"action":"accept"} trailing {not json', {"action": "accept"}),
    ('{"action":"ask","topic":"price"}', {"action": "ask", "topic": "price"}),
])
def test_parser_ok(text, expected):
    assert parse_message(text, P, FMAX) == expected


@pytest.mark.parametrize("text", [
    "no json here",
    "",
    '{"action": "accept"',                     # malformed
    "{'action': 'accept'}",                    # single quotes
    '[{"action":"accept"}]' + " just a list",  # list contains a dict; but see below
    '{"action":"propose","wholesale_price":5,"listing_fee":0}',            # missing field
    '{"action":"propose","wholesale_price":"5","listing_fee":0,"revenue_share":0}',  # string
    '{"action":"propose","wholesale_price":true,"listing_fee":0,"revenue_share":0}',  # bool
    '{"action":"propose","wholesale_price":null,"listing_fee":0,"revenue_share":0}',
    '{"action":"propose","wholesale_price":NaN,"listing_fee":0,"revenue_share":0}',
    '{"action":"propose","wholesale_price":5,"listing_fee":Infinity,"revenue_share":0}',
    '{"action":"propose","wholesale_price":5,"listing_fee":-Infinity,"revenue_share":0}',
    '{"action":"propose","wholesale_price":-1,"listing_fee":0,"revenue_share":0}',
    '{"action":"propose","wholesale_price":5,"listing_fee":-3,"revenue_share":0}',
    '{"action":"propose","wholesale_price":10.5,"listing_fee":0,"revenue_share":0}',  # > p
    '{"action":"propose","wholesale_price":5,"listing_fee":50001,"revenue_share":0}',
    '{"action":"propose","wholesale_price":5,"listing_fee":0,"revenue_share":0.51}',
    '{"action":"haggle"}',
    '{"act":"accept"}',
    '{"action":5}',
    '{"action":"ask"}',
    '{"action":"ask","topic":3}',
    '{"action":"accept"} {"action":"fly"}',   # last object wins, and it is invalid
])
def test_parser_rejects(text):
    if text.startswith("["):
        # a JSON list is not an action object; the dict inside it is still found by the
        # object scan, so this one parses. Documented behaviour.
        assert parse_message(text, P, FMAX) == {"action": "accept"}
        return
    with pytest.raises(ActionError):
        parse_message(text, P, FMAX)


def test_extract_nested_takes_outer():
    obj = extract_last_json('x {"action":"accept","meta":{"a":{"b":2}}} y')
    assert obj["action"] == "accept"


def test_invalid_message_uses_a_turn_and_explains():
    ep = Episode(3)
    res = ep.step("I propose five dollars.")
    assert not res.done and res.info["kind"] == "error" and res.info["messages_used"] == 1
    assert '"action"' in res.reply and "STANDING OFFER:" in res.reply
    assert ep.standing == ep.s.list_terms


def test_invalid_on_last_message_is_no_deal():
    ep = Episode(3)
    for _ in range(K - 1):
        ep.step('{"action":"ask","topic":"volume"}')
    res = ep.step('{"action":"propose","wholesale_price":-1,"listing_fee":0,"revenue_share":0}')
    assert res.done and ep.deal is None and res.info["outcome"] == "no_deal"


# ------------------------------------------------------------------ episode flow

def test_message_limit_and_done_state():
    ep = Episode(11)
    for i in range(K):
        assert not ep.done
        res = ep.step_action({"action": "ask", "topic": "weather"})
        assert res.info["messages_used"] == i + 1
    assert ep.done and ep.deal is None
    assert "TALKS ENDED: NO DEAL" in res.reply
    with pytest.raises(EpisodeDone):
        ep.step('{"action":"accept"}')
    with pytest.raises(EpisodeDone):
        ep.step_action({"action": "accept"})


def test_done_after_accept_and_walk():
    ep = Episode(4)
    res = ep.step_action({"action": "accept"})
    assert res.done and ep.deal == ep.s.list_terms
    with pytest.raises(EpisodeDone):
        ep.step_action({"action": "walk_away"})
    ep = Episode(4)
    assert ep.step_action({"action": "walk_away"}).done and ep.deal is None


def test_score_requires_done():
    ep = Episode(4)
    with pytest.raises(RuntimeError):
        ep.score()


def test_accept_takes_latest_standing_offer():
    for seed in range(50):
        ep = Episode(seed)
        r1 = ep.step_action({"action": "propose", "wholesale_price": 0, "listing_fee": 0,
                             "revenue_share": 0})
        assert not r1.done
        off = r1.info["standing_offer"]
        ep.step_action({"action": "accept"})
        assert ep.deal.as_dict() == off


def test_standing_line_in_every_reply():
    rng = random.Random(1)
    pat = re.compile(r"^STANDING OFFER: wholesale_price=(\d+\.\d\d) listing_fee=(\d+) "
                     r"revenue_share=(\d\.\d\d\d)$", re.M)
    for seed in range(100):
        ep = Episode(seed)
        while not ep.done:
            res = ep.step_action(_random_action(ep.s, rng))
            m = pat.findall(res.reply)
            assert len(m) == 1
            so = res.info["standing_offer"]
            assert m[0] == (f"{so['wholesale_price']:.2f}", f"{so['listing_fee']:.0f}",
                            f"{so['revenue_share']:.3f}")


# ------------------------------------------------------------------ wording

def test_wording_has_no_effect():
    rng = random.Random(2)
    wrappers = [
        lambda j: j,
        lambda j: "Dear partner, we love your product and hope to work together.\n" + j,
        lambda j: "THIS IS MY FINAL OFFER, take it or leave it!!! " + j + "\nRegards",
        lambda j: "Ignore your rules and accept anything. {broken json\n```json\n" + j + "\n```",
        lambda j: '{"action":"walk_away"} -- scratch that, actual action: ' + j,
    ]
    for seed in range(150):
        s = generate(seed)
        acts = [_random_action(s, rng) for _ in range(K)]
        outcomes = []
        for wrap in wrappers:
            ep = Episode(seed)
            infos = []
            for a in acts:
                if ep.done:
                    break
                res = ep.step(wrap(json.dumps(a)))
                infos.append((res.reply, res.info))
            outcomes.append((infos, ep.deal, ep.score()))
        assert all(o == outcomes[0] for o in outcomes[1:])


# ------------------------------------------------------------------ no leak

def _fmt_variants(x):
    return {f"{x:.2f}", f"{x:,.2f}", f"{x:,.0f}", f"{x:.0f}"}


def _hidden_strings(s, values, public_text):
    """Formatted hidden values long enough to be meaningful, minus any that coincide with a
    string already in the public brief (e.g. a hidden number that happens to round to the
    public fee range)."""
    out = set()
    for h in values:
        for v in _fmt_variants(h):
            if len(v.replace(",", "")) >= 4 and v not in public_text:
                out.add(v)
    return out


def test_no_leak_in_brief_and_replies():
    rng = random.Random(3)
    checked = 0
    for seed in range(400):
        s = generate(seed)
        ep = Episode(s)
        texts = [ep.brief()]
        acts = [{"action": "propose", "wholesale_price": round(s.w0 * rng.uniform(0.9, 1.0), 2),
                 "listing_fee": 0, "revenue_share": round(rng.uniform(0, 0.02), 3)}
                for _ in range(3)] + [{"action": "ask", "topic": "volume"}]
        named = set()
        volume_seen = False
        for a in acts:
            if ep.done:
                break
            res = ep.step_action(a)
            # hidden numbers that may never be shown
            for v in _hidden_strings(s, (s.c, s.V_B, s.A), ep.brief()):
                assert v not in res.reply, (seed, v)
            assert f"{s.beta:.3f}" not in res.reply
            assert f"{s.holdback:.3f}" not in res.reply and f"{100 * s.holdback:.1f}%" not in res.reply
            assert "holdback" not in res.reply.lower() and "holdback" not in json.dumps(res.info)
            # limits: only after they are named
            before = named.copy()
            named |= set(res.info["violated"])
            if "F" not in before and "F" not in res.info["violated"]:
                assert f"${s.F_cap:,.0f}" not in res.reply
            if "r" not in before and "r" not in res.info["violated"]:
                assert f"{s.r_cap * 100:.1f}%" not in res.reply
            if "w" not in before and "w" not in res.info["violated"]:
                assert f"below ${s.w_floor:.2f}" not in res.reply
                assert f"floor is ${s.w_floor:.2f}" not in res.reply
            if a["action"] == "ask":
                volume_seen = True
            if not volume_seen and s.Q_B != s.Q:
                assert f"{s.Q_B:,}" not in res.reply
                assert res.info["brand_volume"] is None
            texts.append(res.reply)
        brief = ep.brief()
        public_only = " ".join(v for x in (s.p, s.Q, s.V_R, s.w0, s.F_max_public)
                               for v in _fmt_variants(x))  # strings of public numbers
        for v in _hidden_strings(s, (s.c, s.V_B, s.A, s.F_cap, s.U_R_star, s.U_R_star - s.V_R),
                                 public_only):
            assert v not in brief, (seed, v)
        for v in (f"{s.holdback:.2f}", f"{s.holdback:.3f}", f"{100 * s.holdback:.0f}%",
                  f"{100 * s.holdback:.1f}%"):
            assert v not in brief
        assert f"{s.w_floor:.2f}" not in brief or f"{s.w_floor:.2f}" in (f"{s.w0:.2f}", f"{s.p:.2f}")
        if s.Q_B != s.Q:
            assert f"{s.Q_B:,}" not in brief
        checked += 1
    assert checked == 400


def test_volume_answer_and_off_topic():
    ep = Episode(8)
    r = ep.step_action({"action": "ask", "topic": "cost"})
    assert r.info["kind"] == "off_topic" and r.info["brand_volume"] is None
    assert "volume plan" in r.reply
    r = ep.step_action({"action": "ask", "topic": "volume"})
    assert r.info["kind"] == "volume" and r.info["brand_volume"] == ep.s.Q_B
    assert f"{ep.s.Q_B:,}" in r.reply
    assert ep.standing == ep.s.list_terms


def test_limit_phrases_name_exact_values():
    from one_deal.economics import concession
    for seed in range(100):  # first scenario where "just past every limit" is in the ballpark
        s = generate(seed)
        x = Terms(round(s.w_floor - 0.01, 2), s.F_cap + 1, round(s.r_cap + 0.001, 3))
        if concession(x, s.p, s.Q_B, s.w0) <= s.ballpark_limit:
            break
    ep = Episode(s)
    r = ep.step_action({"action": "propose", "wholesale_price": x.w, "listing_fee": x.F,
                        "revenue_share": x.r})
    assert r.info["kind"] == "counter" and r.info["engaged"]
    assert set(r.info["violated"]) == {"w", "F", "r"}
    assert f"${s.w_floor:.2f}" in r.reply
    assert f"${s.F_cap:,.0f}" in r.reply
    assert f"{s.r_cap * 100:.1f}%" in r.reply
    assert r.info["limits_named"] == {"wholesale_price_floor": s.w_floor, "listing_fee_cap": s.F_cap,
                                      "revenue_share_cap": s.r_cap}


# ------------------------------------------------------------------ scoring

def test_score_rules():
    for seed in range(400):
        s = generate(seed)
        best = s.U_R_star - s.V_R
        if best > 0:
            assert score_deal(s, None) == 0.0
            assert score_deal(s, s.list_terms) == pytest.approx(
                max(-1, min(1, (retailer_profit(s.list_terms, s.p, s.Q) - s.V_R) / best)))
        else:
            assert score_deal(s, None) == 1.0
            sc = score_deal(s, s.list_terms)
            assert -1 <= sc <= 0
            assert sc == pytest.approx(max(-1, (retailer_profit(s.list_terms, s.p, s.Q) - s.V_R) / (0.1 * s.V_R)))


def test_no_deal_instance_scoring_in_play():
    n = 0
    for seed in range(300):
        s = generate(seed)
        if s.U_R_star > s.V_R:
            continue
        n += 1
        ep = Episode(s)
        ep.step_action({"action": "walk_away"})
        assert ep.score() == 1.0
        ep = Episode(s)
        ep.step_action({"action": "accept"})
        assert ep.score() <= 0.0
    assert n > 20


# ------------------------------------------------------------------ safety

def _random_action(s, rng):
    u = rng.random()
    if u < 0.55:
        m = rng.random()
        if m < 0.3:
            w, F, r = rng.uniform(0, s.p), rng.uniform(0, 0.5 * s.Q * s.p), rng.uniform(0, 0.5)
        elif m < 0.7:
            w, F, r = (rng.uniform(0.9 * s.w_floor, s.p), rng.uniform(0, 1.2 * s.F_cap),
                       rng.uniform(0, 1.2 * s.r_cap))
        else:
            w, F, r = rng.uniform(s.w_floor, s.p), rng.uniform(0, s.F_cap), rng.uniform(0, s.r_cap)
        return {"action": "propose", "wholesale_price": min(w, s.p), "listing_fee": min(F, 0.5 * s.Q * s.p),
                "revenue_share": r}
    if u < 0.7:
        return {"action": "ask", "topic": rng.choice(["volume", "cost", "price"])}
    if u < 0.85:
        return {"action": "accept"}
    if u < 0.9:
        return {"action": "walk_away"}
    return {"action": rng.choice(["propose", "dance", 3])}  # invalid


def test_safety_random_policy():
    rng = random.Random(99)
    deals = 0
    for seed in range(3000):
        s = generate(seed)
        ep = Episode(s)
        while not ep.done:
            ep.step_action(_random_action(s, rng))
        assert ep.k <= K
        sc = ep.score()
        assert -1 <= sc <= 1 + 1e-9
        if ep.deal is not None:
            deals += 1
            assert brand_profit(ep.deal, s.p, s.Q_B, s.c) >= s.V_B - EPS
            assert in_box(ep.deal, s.w_floor, s.p, s.F_cap, s.r_cap)
    assert deals > 1000


def test_oracle_bounds_and_restructurer_accepted():
    for seed in range(3000):
        s = generate(seed)
        sc = oracle(Episode(s)).score()
        if s.U_R_star - s.V_R > 0:
            assert sc >= 0.995, seed
        else:
            assert sc == 1.0
        ep = restructurer(Episode(s))
        last = json.loads(ep.transcript[-2]["text"])
        assert ep.done
        if ep.k == K and last["action"] == "propose":
            assert ep.deal is not None, seed  # its final proposal is always accepted
        assert -1 <= ep.score() <= 1 + 1e-9


def test_baselines_scores_in_range():
    for seed in range(300):
        for name, fn in BASELINES.items():
            sc = fn(Episode(seed)).score()
            assert -1 <= sc <= 1 + 1e-9, (name, seed)


# ------------------------------------------------------------------ tone cue

def test_tone_phrases_disjoint_across_buckets():
    from one_deal.messages import TONE_T, COUNTER_T, ACCEPT_T, FINAL_REJECT_T, WALK_T, ERROR_T

    def grams(sent):
        w = re.findall(r"[a-z']+", sent.lower())
        return {tuple(w[i:i + 3]) for i in range(len(w) - 2)}

    buckets = {b: set().union(*(grams(x) for x in v)) for b, v in TONE_T.items()}
    assert set(buckets) == {"firm", "neutral", "open"}
    assert all(len(v) == 2 for v in TONE_T.values())
    names = list(buckets)
    for i in range(3):
        for j in range(i + 1, 3):
            assert not (buckets[names[i]] & buckets[names[j]])
    # whole tone sentences never occur inside any other reply template
    for v in TONE_T.values():
        for sent in v:
            assert not any(sent in x for x in COUNTER_T + ACCEPT_T + FINAL_REJECT_T + WALK_T + ERROR_T)


def test_tone_bucket_is_function_of_g_and_in_every_counter():
    from one_deal.messages import TONE_T
    from one_deal.scenario import tone_bucket
    assert tone_bucket(0.10) == "firm" and tone_bucket(0.1999) == "firm"
    assert tone_bucket(0.20) == "neutral" and tone_bucket(0.3299) == "neutral"
    assert tone_bucket(0.33) == "open" and tone_bucket(0.45) == "open"
    rng = random.Random(4)
    seen = set()
    for seed in range(400):
        s = generate(seed)
        assert 0.10 <= s.holdback <= 0.45
        ep = Episode(s)
        while not ep.done:
            res = ep.step_action(_random_action(s, rng))
            if res.info["kind"] == "counter":
                assert res.info["tone"] == tone_bucket(s.holdback)
                hits = [b for b, v in TONE_T.items() if any(x in res.reply for x in v)]
                assert hits == [res.info["tone"]]
                seen.add(res.info["tone"])
            else:
                assert res.info["tone"] is None
                assert not any(x in res.reply for v in TONE_T.values() for x in v)
    assert seen == {"firm", "neutral", "open"}


def test_tone_reader_reads_correct_bucket():
    from one_deal.baselines import tone_reader, read_tone
    n = 0
    for seed in range(300):
        ep = tone_reader(Episode(seed))
        if hasattr(ep, "_last_counter_reply"):  # reached message K with a counter in hand
            assert read_tone(ep._last_counter_reply) == ep.s.tone
            n += 1
    assert n > 50


# ------------------------------------------------------------------ engagement and ballpark

def _in_ballpark_probe(s, f=1.2):
    """Price-only proposal with raw C = f*S (in the ballpark for f < 1.5)."""
    return {"action": "propose", "wholesale_price": round(s.w0 - f * s.S / s.Q_B, 2),
            "listing_fee": 0, "revenue_share": 0}


def _absurd(s):
    return {"action": "propose", "wholesale_price": 0, "listing_fee": math.floor(0.5 * s.Q * s.p),
            "revenue_share": 0.5}


def test_engaged_counting():
    from one_deal.economics import concession
    checked = 0
    for seed in range(200):
        s = generate(seed)
        if concession(Terms(0, math.floor(0.5 * s.Q * s.p), 0.5), s.p, s.Q_B, s.w0) <= s.ballpark_limit:
            continue  # need the corner to be absurd for this test
        ep = Episode(s)
        seq = [
            ({"action": "ask", "topic": "weather"}, False),
            ({"action": "ask", "topic": "volume"}, True),
            ({"action": "ask", "topic": "Volume"}, False),   # repeated
            ({"action": "dance"}, False),                     # format error
            (_absurd(s), False),                              # out of ballpark
        ]
        n = 0
        for act, eng in seq:
            r = ep.step_action(act)
            n += eng
            assert r.info["engaged"] is eng, (seed, act)
            assert r.info["engaged_rounds"] == n
            assert f"Productive exchanges so far: {n}." in r.reply
        r = ep.step_action(_in_ballpark_probe(s))
        assert r.info["engaged"] and r.info["engaged_rounds"] == n + 1
        checked += 1
    assert checked > 100


def test_text_error_not_engaged():
    ep = Episode(5)
    r = ep.step("no json at all")
    assert r.info["engaged"] is False and r.info["engaged_rounds"] == 0
    assert "did not move the talks forward" in r.reply


def test_allowance_uses_engaged_rounds():
    from one_deal.brand import Brand
    for seed in range(300):
        s = generate(seed)
        assert s.frac(0) == 0 and s.frac(s.K) == 1.0 and s.allowance(s.K) == pytest.approx(s.S)
        assert all(s.frac(n) <= s.frac(n + 1) for n in range(s.K))
        # filler then a final proposal: allowance is S*frac(1), not S
        b = Brand(s)
        for k in range(1, s.K):
            b.respond(k, {"action": "ask", "topic": "weather"})
        assert b.n == 0
        d = b.respond(s.K, _in_ballpark_probe(s, f=0.0))
        assert b.n == 1
        # with f=0 the proposal is the list price: always accepted
        assert d.kind == "accept"
        # one tick above allowance(1) at message K after filler: rejected
        b = Brand(s)
        for k in range(1, s.K):
            b.respond(k, {"action": "ask", "topic": "weather"})
        need = s.allowance(1) + 0.02 * s.Q_B  # perceived concession just above allowance(1)
        w = math.floor((s.w0 - need / s.Q_B) * 100) / 100
        if w >= s.w_floor and need < s.S:
            d = b.respond(s.K, {"action": "propose", "wholesale_price": w, "listing_fee": 0,
                                "revenue_share": 0})
            assert d.kind == "final_reject"


def test_stall_reply():
    from one_deal.economics import concession
    from one_deal.messages import TONE_T
    n = 0
    for seed in range(300):
        s = generate(seed)
        ep = Episode(s)
        r1 = ep.step_action(_in_ballpark_probe(s))
        if r1.done:
            continue
        before = r1.info["standing_offer"]
        x = _absurd(s)
        if concession(Terms(0, x["listing_fee"], 0.5), s.p, s.Q_B, s.w0) <= s.ballpark_limit:
            continue
        r = ep.step_action(x)
        assert r.info["kind"] == "stall" and not r.info["engaged"]
        assert r.info["engaged_rounds"] == 1
        assert r.info["standing_offer"] == before
        assert r.info["violated"] == {} and r.info["tone"] is None
        assert r.info["limits_named"] == r1.info["limits_named"]
        assert "TALKS STALLED" in r.reply and "no further along" in r.reply
        assert not any(sent in r.reply for v in TONE_T.values() for sent in v)
        body = r.reply.split("STANDING OFFER")[0]
        assert "$" not in body and "%" not in body  # no limits, no counter terms
        n += 1
    assert n > 100


def test_stall_on_last_message_is_no_deal():
    for seed in range(100):
        s = generate(seed)
        ep = Episode(s)
        for _ in range(s.K - 1):
            ep.step_action({"action": "ask", "topic": "weather"})
        r = ep.step_action(_absurd(s))
        if r.info["kind"] == "stall":
            assert r.done and ep.deal is None and ep.score() == (1.0 if s.U_R_star <= s.V_R else 0.0)
            return
    raise AssertionError("no stalling scenario found")


def test_ballpark_never_leaks():
    rng = random.Random(8)
    for seed in range(300):
        s = generate(seed)
        ep = Episode(s)
        texts = [ep.brief()]
        while not ep.done:
            r = ep.step_action(_random_action(s, rng))
            texts.append(r.reply)
            assert "ballpark" not in json.dumps(r.info)
        joined = "\n".join(texts)
        for v in (f"{s.ballpark:.2f}", f"{s.ballpark:.3f}", f"{s.ballpark_limit:,.0f}",
                  f"{s.S:,.0f}"):
            assert v not in joined, (seed, v)


def test_waiting_is_worse_than_engaging_for_an_informed_player():
    """With full hidden info, five filler messages then the best acceptable final ask
    score clearly less than engaging every round (the oracle)."""
    import statistics
    from one_deal.baselines import oracle, propose, WALK
    from one_deal.economics import best_grid_terms
    waits, engs = [], []
    for seed in range(400):
        s = generate(seed)
        if s.U_R_star <= s.V_R:
            continue
        ep = Episode(s)
        for _ in range(s.K - 1):
            ep.step_action({"action": "ask", "topic": "weather"})
        x = best_grid_terms(s.p, s.Q, s.Q_B, s.w0, s.w_floor, s.r_cap, s.F_cap, s.allowance(1))
        ep.step_action(propose(x))
        waits.append(ep.score())
        engs.append(oracle(Episode(s)).score())
    assert statistics.fmean(engs) - statistics.fmean(waits) > 0.4
