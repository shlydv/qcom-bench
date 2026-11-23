"""Tests of the fine-tuning data builder (scripts/build_sft_data.py, one_deal_training.sft_data) on
small synthetic run folders; the real teacher games are not used."""

import json
import random
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from one_deal_training import sft_data  # noqa: E402
import build_sft_data  # noqa: E402

STYLES = ["schedule", "reciprocator", "deadline", "anchored", "impatient"]
REASON = "SECRET-REASONING-MARKER"


def make_record(seed, style, no_deal, score, *, tool_errors=0, text_only=0, abandoned=False, status="done",
                args=None, dict_args=False):
    args = args if args is not None else '{"wholesale_price":7.5,"listing_fee":100,"revenue_share":0.02}'
    tc_args = json.loads(args) if dict_args else args
    msgs = [{"role": "system", "content": "brief"}, {"role": "user", "content": "kickoff"},
            {"role": "assistant", "content": None, "reasoning": REASON, "reasoning_content": REASON + "2",
             "tool_calls": [{"type": "function", "index": 0, "id": f"c{seed}a",
                             "function": {"name": "get_forecast", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": f"c{seed}a", "content": '{"forecast_units": 100}'},
            {"role": "assistant", "content": "None", "reasoning": REASON,
             "tool_calls": [{"type": "function", "id": f"c{seed}b",
                             "function": {"name": "propose_terms", "arguments": tc_args}}]},
            {"role": "tool", "tool_call_id": f"c{seed}b", "content": '{"result": "accepted"}'}]
    return {"seed": seed, "status": status, "score": score, "outcome": "deal", "abandoned": abandoned,
            "tool_errors": tool_errors, "text_only_turns": text_only, "env": "styles",
            "scenario": {"public": {}, "hidden": {"style": style, "no_deal": no_deal}}, "messages": msgs}


def write_run(path: Path, recs):
    path.mkdir(parents=True, exist_ok=True)
    with open(path / "episodes.jsonl", "w") as f:
        for r in recs:
            f.write(json.dumps(r) + "\n")
    return path


@pytest.fixture
def runs(tmp_path):
    rnd = random.Random(1)
    a, b = [], []
    seed = 100000
    for run, recs in (("teacherA", a), ("teacherB", b)):
        for style in STYLES:
            for no_deal in (False, True):
                for _ in range(rnd.randint(6, 14) if not no_deal else rnd.randint(3, 6)):
                    seed += 1
                    recs.append(make_record(seed, style, no_deal, round(rnd.uniform(-0.2, 1.0), 4),
                                            dict_args=rnd.random() < 0.3))
    # rule violations and an errored line followed by a rerun of the same seed
    a.append(make_record(1, "schedule", False, 0.9, tool_errors=1))
    a.append(make_record(2, "schedule", False, 0.9, text_only=1))
    a.append(make_record(3, "schedule", False, 0.9, abandoned=True))
    a.append(make_record(4, "schedule", False, None))
    a.append(make_record(5, "schedule", False, None, status="error"))
    a.append(make_record(6, "schedule", False, None, status="error"))
    a.append(make_record(6, "schedule", False, 0.5))  # the rerun replaces the error
    return [write_run(tmp_path / "teacherA", a), write_run(tmp_path / "teacherB", b)]


def build(runs, out, **kw):
    kw.setdefault("holdout_style", "impatient")
    kw.setdefault("keep", 0.4)
    kw.setdefault("rng", 0)
    return sft_data.build(runs, out, **kw)


def read(path):
    return [json.loads(line) for line in open(path)]


def test_strata_sizes_equal_and_selection_rules(runs, tmp_path):
    stats = build(runs, tmp_path / "o")
    filt, ctrl = read(tmp_path / "o/filtered.jsonl"), read(tmp_path / "o/control.jsonl")
    key = lambda g: (g["teacher"], g["style"], g["no_deal"])
    cnt = lambda gs: {k: sum(1 for g in gs if key(g) == k) for k in {key(g) for g in gs}}
    assert cnt(filt) == cnt(ctrl) and len(filt) == len(ctrl) > 0
    for s in stats["strata"]:
        assert s["filtered"] == s["control"] == sft_data.n_keep(s["all"], 0.4)
    # strata are (teacher, style, no_deal): both teachers present
    assert {g["teacher"] for g in filt} == {"teacherA", "teacherB"}


def test_heldout_style_absent_and_counted(runs, tmp_path):
    stats = build(runs, tmp_path / "o")
    for name in ("filtered", "control"):
        assert all(g["style"] != "impatient" for g in read(tmp_path / f"o/{name}.jsonl"))
    assert stats["drops"]["heldout_style"] > 0
    assert all(s["style"] != "impatient" for s in stats["strata"])
    no_holdout = build(runs, tmp_path / "o2", holdout_style=None)
    assert any(s["style"] == "impatient" for s in no_holdout["strata"])


def test_drop_rules_and_latest_nonerror_record(runs, tmp_path):
    stats = build(runs, tmp_path / "o")
    d = stats["drops"]
    assert (d["tool_errors"], d["text_only_turns"], d["abandoned"], d["no_score"]) == (1, 1, 1, 1)
    assert d["no_scored_record"] == 1  # seed 5 has only an errored line
    ids = {g["id"] for g in read(tmp_path / "o/filtered.jsonl")} | {g["id"] for g in read(tmp_path / "o/control.jsonl")}
    assert not ({"teacherA:1", "teacherA:2", "teacherA:3", "teacherA:4", "teacherA:5"} & ids)
    games, _, _ = sft_data.collect(runs, "impatient")
    assert [g["score"] for g in games if g["id"] == "teacherA:6"] == [0.5]


def test_filtered_mean_at_least_control(runs, tmp_path):
    for rng in range(5):
        stats = build(runs, tmp_path / f"o{rng}", rng=rng)
        assert stats["sets"]["filtered"]["mean_score"] >= stats["sets"]["control"]["mean_score"]
        for style, v in stats["mean_score_by_style"]["filtered"].items():
            assert v >= stats["mean_score_by_style"]["control"][style]
    filt = read(tmp_path / "o0/filtered.jsonl")
    games = sft_data.collect(runs, "impatient")[0]
    # within a stratum the kept games are the top scores
    for k in {(g["teacher"], g["style"], g["no_deal"]) for g in filt}:
        kept = sorted((g["score"] for g in filt if (g["teacher"], g["style"], g["no_deal"]) == k), reverse=True)
        all_k = sorted((g["score"] for g in games if (g["teacher"], g["style"], g["no_deal"]) == k), reverse=True)
        assert kept == all_k[:len(kept)]


def test_no_reasoning_leaks(runs, tmp_path):
    build(runs, tmp_path / "o")
    for name in ("filtered", "control"):
        text = (tmp_path / f"o/{name}.jsonl").read_text()
        assert REASON not in text
        for g in read(tmp_path / f"o/{name}.jsonl"):
            for m in g["messages"]:
                if m["role"] == "assistant":
                    assert set(m) <= {"role", "content", "tool_calls"}
                    assert isinstance(m["content"], str) and m["content"] != "None"
                elif m["role"] == "tool":
                    assert set(m) == {"role", "tool_call_id", "content"}
                else:
                    assert set(m) == {"role", "content"}


def test_deterministic_for_fixed_rng(runs, tmp_path):
    build(runs, tmp_path / "x", rng=7)
    build(runs, tmp_path / "y", rng=7)
    build(runs, tmp_path / "z", rng=8)
    for name in ("filtered", "control"):
        assert (tmp_path / f"x/{name}.jsonl").read_bytes() == (tmp_path / f"y/{name}.jsonl").read_bytes()
    assert (tmp_path / "x/control.jsonl").read_bytes() != (tmp_path / "z/control.jsonl").read_bytes()
    assert (tmp_path / "x/filtered.jsonl").read_bytes() == (tmp_path / "z/filtered.jsonl").read_bytes()


def test_tool_call_arguments_are_valid_json_strings(runs, tmp_path):
    build(runs, tmp_path / "o")
    n = 0
    for name in ("filtered", "control"):
        for g in read(tmp_path / f"o/{name}.jsonl"):
            assert g["tools"], "tool schema list must be non-empty"
            ids = set()
            for m in g["messages"]:
                for tc in m.get("tool_calls") or []:
                    assert isinstance(tc["function"]["arguments"], str)
                    assert isinstance(json.loads(tc["function"]["arguments"]), dict)
                    assert tc["function"]["name"]
                    ids.add(tc["id"])
                    n += 1
                if m["role"] == "tool":
                    assert m["tool_call_id"] in ids
    assert n > 0


def test_invalid_arguments_drop_the_game(tmp_path):
    good = make_record(10, "schedule", False, 0.5)
    bad = make_record(11, "schedule", False, 0.6, args="{not json")
    run = write_run(tmp_path / "t", [good, bad])
    stats = build([run], tmp_path / "o", holdout_style=None, keep=1.0)
    assert stats["drops"]["bad_tool_arguments"] == 1
    assert [g["seed"] for g in read(tmp_path / "o/filtered.jsonl")] == [10]


def test_cli_prints_table_and_writes_stats(runs, tmp_path, capsys):
    rc = build_sft_data.main(["--runs", *map(str, runs), "--out", str(tmp_path / "o"), "--holdout-style", "impatient",
                              "--keep", "0.4", "--rng", "0"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "TOTAL" in out and "mean score by style" in out and "dropped by rule" in out and "rough tokens" in out
    st = json.loads((tmp_path / "o/stats.json").read_text())
    assert st["sets"]["filtered"]["n"] == st["sets"]["control"]["n"] and st["n_tools"] > 0
