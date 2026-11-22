"""Season category history (public clues about the hidden regime) and the regime-reading players."""

import hashlib
import json
import math
import statistics as st

import pytest

from one_deal.season import scenario as S
from one_deal.season.env import SeasonEpisode
from one_deal.season.registry import READERS, all_players
from one_deal.season.scenario import SeasonScenario, generate
from one_deal.season.strategies import (STYLES, history_estimates, make_player, regime_oracle_pick,
                                        regime_reader_pick)

# sha256 of the canonical dump of every number that existed before the history was added, seeds 0..199
PINNED_HASH = "da5f6ce88d61d8070bc5a280bc725329e2f4d59b14e2e8c0116f0ebf53c0e2ef"


def _existing_fields_hash(n=200):
    h = hashlib.sha256()
    for seed in range(n):
        sc = generate(seed)
        pub = {k: v for k, v in sc.public().items() if k != "history"}
        d = {"public": pub, "hidden": sc.hidden(), "search_product": sc.search_product,
             "search_segment": sc.search_segment, "demand_noise": sc.demand_noise}
        h.update(json.dumps(d, sort_keys=True, default=repr).encode())
    return h.hexdigest()


def test_existing_numbers_of_seeds_0_to_199_are_unchanged():
    assert _existing_fields_hash() == PINNED_HASH


def _corr(a, b):
    ma, mb = st.mean(a), st.mean(b)
    return (sum((x - ma) * (y - mb) for x, y in zip(a, b))
            / math.sqrt(sum((x - ma) ** 2 for x in a) * sum((y - mb) ** 2 for y in b)))


def test_history_shape_and_determinism():
    for seed in (0, 1, 2, 77):
        h = generate(seed).history
        assert h == generate(seed).history
        assert len(h["launches"]) == S.N_HIST_LAUNCHES and len(h["renewals"]) == S.N_HIST_RENEWALS
        for L in h["launches"]:
            assert set(L) == {"segment", "house_forecast", "pre_launch_searches", "mean_units_per_period", "outcome"}
            hf = L["house_forecast"]
            assert hf["low"] < hf["mid"] < hf["high"] and len(L["pre_launch_searches"]) == S.PRESEASON
            assert L["outcome"] in ("hit", "ok", "flop") and L["segment"] in generate(seed).segment_names
        treat = [r["treatment"] for r in h["renewals"]]
        assert treat.count("pushed hard") == treat.count("left a generous deal") == S.N_HIST_RENEWALS // 2
        for r in h["renewals"]:
            words = S.HIST_PUSHED_WORDS if r["treatment"] == "pushed hard" else S.HIST_GENEROUS_WORDS
            assert r["outcome"] in words and r["brand_type"] in ("challenger", "regional", "national")
            assert set(r) == {"brand_type", "treatment", "outcome"}
    assert generate(3).history != generate(4).history
    assert generate(3).public()["history"] == generate(3).history
    assert SeasonEpisode(3).public()["history"] == generate(3).history
    assert SeasonEpisode(3).history() == generate(3).history


def test_history_is_a_copy():
    sc = generate(5)
    sc.public()["history"]["launches"].clear()
    assert len(sc.history["launches"]) == S.N_HIST_LAUNCHES
    SeasonEpisode(sc).history()["renewals"].clear()
    assert len(sc.history["renewals"]) == S.N_HIST_RENEWALS


def _all_keys(x):
    if isinstance(x, dict):
        for k, v in x.items():
            yield str(k)
            yield from _all_keys(v)
    elif isinstance(x, (list, tuple)):
        for v in x:
            yield from _all_keys(v)


def test_no_regime_leak_in_public_views():
    for seed in range(0, 40):
        sc = generate(seed)
        views = [sc.public(), SeasonEpisode(sc).public()]
        for v in views:
            keys = set(_all_keys(v))
            assert not keys & {"memory_strength", "hit_share", "signal_sigma", "regime"}
            text = json.dumps(v, default=repr)
            for num in (sc.memory_strength, sc.hit_share, sc.signal_sigma):
                assert repr(num) not in text and f"{num:.4f}" not in text
    # the shown text of season-show's public part carries none of them either
    import io, contextlib
    from one_deal.season.show import show_season
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        show_season(4, "do_nothing", out=lambda s: print(s))
    sc = generate(4)
    shown = buf.getvalue().split("HIDDEN")[0]
    assert "CATEGORY HISTORY" in shown
    for num in (sc.memory_strength, sc.hit_share, sc.signal_sigma):
        assert f"{num:.3f}" not in shown


def test_history_statistics_move_with_the_regime():
    seeds = range(10000, 10300)
    scs = [generate(s) for s in seeds]
    hits = [sum(L["outcome"] == "hit" for L in sc.history["launches"]) for sc in scs]
    assert _corr(hits, [sc.hit_share for sc in scs]) > 0.45
    # share of pushed brands that came back near list terms, and room gained by generous ones
    push = [sum(S.HIST_PUSHED_WORDS.index(r["outcome"]) for r in sc.history["renewals"]
                if r["treatment"] == "pushed hard") for sc in scs]
    gen = [sum(S.HIST_GENEROUS_WORDS.index(r["outcome"]) for r in sc.history["renewals"]
               if r["treatment"] != "pushed hard") for sc in scs]
    mem = [sc.memory_strength for sc in scs]
    assert _corr(push, mem) > 0.7 and _corr(gen, mem) > 0.4
    # the search clue: how well search tracks sales moves with signal_sigma
    sig = [history_estimates(sc.history)["signal"] for sc in scs]
    assert _corr(sig, [-sc.signal_sigma for sc in scs]) > 0.5
    # brand type is flavour only: no outcome difference by type
    by = {}
    for sc in scs:
        for r in sc.history["renewals"]:
            if r["treatment"] == "pushed hard":
                by.setdefault(r["brand_type"], []).append(S.HIST_PUSHED_WORDS.index(r["outcome"]))
    means = [st.mean(v) for v in by.values()]
    assert len(means) == 3 and max(means) - min(means) < 0.2


def test_regime_players_are_registered_and_oracle_is_marked():
    pl = all_players()
    assert set(READERS) == {"regime_reader", "regime_reader_shuffled", "regime_oracle_chooser"} <= set(pl)


def test_reader_plays_exactly_the_style_its_rule_picks():
    picked = set()
    for seed in range(12):
        sc = generate(seed)
        style = regime_reader_pick(sc.history)
        picked.add(style)
        a = READERS["regime_reader"](SeasonEpisode(sc)).result(score=False)
        b = make_player(style)(SeasonEpisode(sc)).result(score=False)
        assert a["profit"] == b["profit"]
        o = regime_oracle_pick(sc)
        assert READERS["regime_oracle_chooser"](SeasonEpisode(sc)).result(score=False)["profit"] == \
            make_player(o)(SeasonEpisode(sc)).result(score=False)["profit"]
    assert picked <= set(STYLES)


def test_reader_uses_public_information_only(monkeypatch):
    def boom(self):
        raise AssertionError("hidden() was read")
    monkeypatch.setattr(SeasonScenario, "hidden", boom)
    monkeypatch.setattr(SeasonEpisode, "hidden", boom)
    for name in ("regime_reader", "regime_reader_shuffled"):
        ep = READERS[name](SeasonEpisode(7))
        assert ep.result(score=False)["profit"] is not None
    # and its pick is a function of the history alone
    assert regime_reader_pick(generate(7).history) in STYLES


def test_shuffled_reader_reads_the_next_seeds_history():
    found = 0
    for seed in range(60):
        own, nxt = regime_reader_pick(generate(seed).history), regime_reader_pick(generate(seed + 1).history)
        if own == nxt:
            continue
        found += 1
        sc = generate(seed)
        shuf = READERS["regime_reader_shuffled"](SeasonEpisode(sc)).result(score=False)["profit"]
        assert shuf == make_player(nxt)(SeasonEpisode(sc)).result(score=False)["profit"]
        assert shuf != make_player(own)(SeasonEpisode(sc)).result(score=False)["profit"]
        if found >= 2:
            break
    assert found >= 1


def test_estimates_ranges_and_rule_uses_all_three_styles_across_seeds():
    picks = {regime_reader_pick(generate(s).history) for s in range(200)}
    assert picks == {"squeezer", "relationship", "early_bettor"}
    for s in range(30):
        e = history_estimates(generate(s).history)
        assert 0.0 <= e["memory"] <= 1.0 and 0.0 <= e["hit"] <= 1.0 and e["signal"] <= 0.0
