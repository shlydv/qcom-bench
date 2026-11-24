"""Tests of the run-2 data builder (one_deal_training.selfplay_data) on small synthetic rep folders."""

import json
from pathlib import Path

import pytest

from one_deal_training import selfplay_data as spd
from one_deal_training import sft_data

TOP_KEYS = {"id", "teacher", "seed", "style", "no_deal", "score", "messages", "tools"}


def record(seed, score, style="schedule", no_deal=False, *, tool_errors=0, abandoned=False, status="done"):
    msgs = [{"role": "system", "content": "brief"}, {"role": "user", "content": "kickoff"},
            {"role": "assistant", "content": None, "reasoning_content": "think",
             "tool_calls": [{"type": "function", "id": f"c{seed}",
                             "function": {"name": "get_forecast", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": f"c{seed}", "content": "{}"}]
    return {"seed": seed, "status": status, "score": score, "outcome": "deal", "abandoned": abandoned,
            "tool_errors": tool_errors, "text_only_turns": 0, "env": "styles",
            "scenario": {"public": {}, "hidden": {"style": style, "no_deal": no_deal}}, "messages": msgs}


def write_rep(root, name, recs):
    d = Path(root) / name
    d.mkdir(parents=True)
    with open(d / "episodes.jsonl", "w") as f:
        for r in recs:
            f.write(json.dumps(r) + "\n")
    return d


def read(path):
    return [json.loads(line) for line in open(path)]


@pytest.fixture
def reps(tmp_path):
    """Seeds 1..20, four reps; scores vary per rep so best and random differ."""
    out = []
    for k in range(4):
        recs = [record(s, round(((s * 7 + k * 3) % 10) / 10, 2), style=("deadline" if s % 2 else "anchored"),
                       no_deal=(s % 5 == 0)) for s in range(1, 21)]
        out.append(write_rep(tmp_path / "gen", f"rep{k}", recs))
    return out


def test_best_is_max_per_seed_and_tie_takes_lowest_rep(reps, tmp_path):
    spd.build(reps, tmp_path / "o", min_best=None)
    best = {g["seed"]: g for g in read(tmp_path / "o/best.jsonl")}
    allg = {}
    for rd in reps:
        for r in sft_data.load_run(rd)[0]:
            allg.setdefault(r["seed"], []).append((r["score"], rd.name))
    for seed, g in best.items():
        top = max(s for s, _n in allg[seed])
        assert g["score"] == top
        assert g["teacher"] == min(n for s, n in allg[seed] if s == top)
    # explicit tie
    tie = [write_rep(tmp_path / "t", "repB", [record(1, 0.5)]), write_rep(tmp_path / "t", "repA", [record(1, 0.5)])]
    spd.build(tie, tmp_path / "ot", min_best=None)
    assert read(tmp_path / "ot/best.jsonl")[0]["teacher"] == "repA"


def test_random_deterministic_and_changes_with_rng(reps, tmp_path):
    spd.build(reps, tmp_path / "a", rng=3)
    spd.build(reps, tmp_path / "b", rng=3)
    spd.build(reps, tmp_path / "c", rng=4)
    assert (tmp_path / "a/random.jsonl").read_bytes() == (tmp_path / "b/random.jsonl").read_bytes()
    assert (tmp_path / "a/random.jsonl").read_bytes() != (tmp_path / "c/random.jsonl").read_bytes()
    assert (tmp_path / "a/best.jsonl").read_bytes() == (tmp_path / "c/best.jsonl").read_bytes()


def test_same_seeds_and_sizes_and_keys(reps, tmp_path):
    stats = spd.build(reps, tmp_path / "o")
    best, rnd = read(tmp_path / "o/best.jsonl"), read(tmp_path / "o/random.jsonl")
    assert [g["seed"] for g in best] == [g["seed"] for g in rnd] == sorted(g["seed"] for g in best)
    assert len(best) == len(rnd) == stats["n_games"]["best"] == stats["n_games"]["random"] > 0
    for g in best + rnd:
        assert set(g) == TOP_KEYS and g["tools"]
        assert all(m["role"] != "assistant" or "reasoning_content" not in m for m in g["messages"])
    # exactly the keys sft_data.build writes
    sft = sft_data.build(reps, tmp_path / "s", holdout_style=None, keep=0.5)
    assert set(read(tmp_path / "s/filtered.jsonl")[0]) == TOP_KEYS
    assert stats["share_best_strictly_higher"] is not None and 0 <= stats["share_best_strictly_higher"] <= 1
    assert stats["mean_score"]["best"] >= stats["mean_score"]["random"]
    assert json.loads((tmp_path / "o/stats.json").read_text())["seeds"]["kept"] == len(best)
    assert "best" in spd.format_stats(stats)


def test_heldout_style_dropped(tmp_path):
    rd = [write_rep(tmp_path, f"rep{k}", [record(1, 0.4, "impatient"), record(2, 0.5, "deadline")]) for k in range(2)]
    stats = spd.build(rd, tmp_path / "o", heldout_style="impatient", min_best=None)
    assert [g["seed"] for g in read(tmp_path / "o/best.jsonl")] == [2]
    assert stats["drops"]["heldout_style"] == 2
    assert "impatient" not in stats["by_style"]


def test_bad_games_never_chosen(tmp_path):
    a = write_rep(tmp_path, "rep0", [record(1, 0.9, tool_errors=2), record(2, 0.9, abandoned=True), record(3, 0.1)])
    b = write_rep(tmp_path, "rep1", [record(1, 0.2), record(2, 0.3), record(3, 0.2)])
    c = write_rep(tmp_path, "rep2", [record(1, 0.1), record(2, 0.1), record(3, 0.6, status="error")])
    spd.build([a, b, c], tmp_path / "o", min_best=None)
    best = {g["seed"]: g for g in read(tmp_path / "o/best.jsonl")}
    rnd = {g["seed"]: g for g in read(tmp_path / "o/random.jsonl")}
    assert best[1]["teacher"] == "rep1" and best[2]["teacher"] == "rep1" and best[3]["teacher"] == "rep1"
    assert best[3]["score"] == 0.2  # the 0.6 game errored out
    assert all(g["teacher"] != "rep0" for s, g in rnd.items() if s in (1, 2))


def test_min_candidates_and_min_best(tmp_path):
    a = write_rep(tmp_path, "rep0", [record(1, 0.5), record(2, 0.0), record(3, 0.7)])
    b = write_rep(tmp_path, "rep1", [record(1, 0.4), record(2, 0.0)])
    stats = spd.build([a, b], tmp_path / "o")  # defaults: 2 candidates, best strictly > 0
    assert [g["seed"] for g in read(tmp_path / "o/best.jsonl")] == [1]
    assert stats["seeds"]["dropped"]["too_few_candidates"] == 1 and stats["seeds"]["dropped"]["best_score_too_low"] == 1
    stats = spd.build([a, b], tmp_path / "o2", min_best=None)
    assert [g["seed"] for g in read(tmp_path / "o2/best.jsonl")] == [1, 2]
    stats = spd.build([a, b], tmp_path / "o3", min_best=None, min_candidates=1)
    assert [g["seed"] for g in read(tmp_path / "o3/best.jsonl")] == [1, 2, 3]
    assert stats["seeds"] == {"seen": 3, "kept": 3, "dropped": {"too_few_candidates": 0, "best_score_too_low": 0,
                                                                 "over_max_games": 0}}


def test_max_games_keeps_lowest_seeds(reps, tmp_path):
    stats = spd.build(reps, tmp_path / "o", min_best=None, max_games=7)
    assert [g["seed"] for g in read(tmp_path / "o/best.jsonl")] == list(range(1, 8))
    assert [g["seed"] for g in read(tmp_path / "o/random.jsonl")] == list(range(1, 8))
    assert stats["seeds"]["dropped"]["over_max_games"] == 13


def test_no_deal_counts(tmp_path):
    a = write_rep(tmp_path, "rep0", [record(1, 0.0, no_deal=True), record(2, 0.0, no_deal=True), record(3, 0.3)])
    b = write_rep(tmp_path, "rep1", [record(1, 0.4, no_deal=True), record(2, 0.0, no_deal=True), record(3, 0.2)])
    stats = spd.build([a, b], tmp_path / "o", min_best=None)
    assert stats["by_no_deal"] == {"no_deal": 2, "deal": 1}
    nd = stats["no_deal_seeds"]
    assert nd["n"] == 2 and nd["best_score_positive"] == 1 and nd["random_score_positive"] <= 1
    assert stats["per_rep"]["rep0"] == {"records": 3, "usable": 3}


def test_pick_seeds_skips_heldout_and_matches_played_style():
    from one_deal.styles.env import StyledEpisode
    seeds = spd.pick_seeds(200000, 25, "impatient")
    assert len(seeds) == 25 and seeds == sorted(seeds) and len(set(seeds)) == 25 and seeds[0] >= 200000
    assert spd.pick_seeds(200000, 25, "impatient") == seeds
    for s in seeds:
        assert StyledEpisode(s).s.hidden()["style"] != "impatient"
    # a seed that was skipped really has the held-out style
    skipped = [s for s in range(200000, seeds[-1]) if s not in seeds]
    assert skipped and all(StyledEpisode(s).s.hidden()["style"] == "impatient" for s in skipped)
    assert len(spd.pick_seeds(0, 5, "no-such-style")) == 5 and spd.pick_seeds(0, 5, "no-such-style") == list(range(5))
