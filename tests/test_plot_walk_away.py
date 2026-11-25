import math
import statistics as st
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import plot_walk_away as pw  # noqa: E402

PUB = {"forecast_units": 100, "retail_price": 10.0, "outside_option": 50.0}
LOSING_TERMS = {"wholesale_price": 9.9, "revenue_share": 0, "listing_fee": 0}  # gain = 10 - 50 < 0


def rec(seed, score=0.0, **kw):
    return {"seed": seed, "score": score, "error": None,
            "scenario": {"hidden": {"no_deal": True}, "public": PUB}, **kw}


def test_ending_each_class():
    assert pw.ending(rec(1, outcome="deal", final_terms=LOSING_TERMS)) == "signed"
    assert pw.ending(rec(2, abandoned=True, outcome="no_deal")) == "limit"
    assert pw.ending(rec(3, outcome="no_deal", tool_calls={"walk_away": 1})) == "walked"
    assert pw.ending(rec(4, outcome="no_deal", tool_calls={})) == "ran_out"
    assert pw.ending(rec(5, outcome="no_deal", tool_calls=None)) == "ran_out"


def test_ending_raises_when_nothing_fits():
    with pytest.raises(ValueError, match="seed 7"):
        pw.ending(rec(7, outcome="deal", final_terms=None))


def test_ending_counts_sum_and_losing_deal_assertion():
    by = {1: rec(1, outcome="deal", final_terms=LOSING_TERMS), 2: rec(2, outcome="no_deal")}
    c = pw.ending_counts(by)
    assert c == {"n": 2, "signed": 1, "walked": 0, "ran_out": 1, "limit": 0}
    good = dict(LOSING_TERMS, wholesale_price=1.0)  # gain = 900 - 50 > 0
    with pytest.raises(AssertionError):
        pw.ending_counts({1: rec(1, outcome="deal", final_terms=good)})


def test_mse_matches_stdlib():
    xs = [0.1, 0.5, -0.3, 0.9]
    d = pw.mse(xs)
    assert d["n"] == 4
    assert d["mean"] == round(st.fmean(xs), 4)
    assert d["se"] == round(st.pstdev(xs) / math.sqrt(4), 4)
    assert pw.mse([0.3]) == {"n": 1, "mean": 0.3, "se": 0.0}


def test_gap_uses_only_shared_seeds():
    a = {1: rec(1, 1.0), 2: rec(2, 0.5), 3: rec(3, 9.0)}
    b = {1: rec(1, 0.0), 2: rec(2, 0.0), 4: rec(4, -9.0)}
    d = pw.gap_stats(a, b)
    assert d["n"] == 2
    assert d["mean"] == 0.75
    assert d["se"] == round(st.pstdev([1.0, 0.5]) / math.sqrt(2), 4)


def test_fmt2_minus_and_zero():
    assert pw.fmt2(-0.442) == "−0.44"
    assert pw.fmt2(-0.003) == "0.00"
    assert pw.fmt2(0.4304) == "0.43"
