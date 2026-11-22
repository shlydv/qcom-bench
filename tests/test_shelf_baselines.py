import pytest

from one_deal.cli import main, run_shelf_baselines
from one_deal.shelf.baselines import SHELF_BASELINES, dump_one_brand, rule_breaker
from one_deal.shelf.env import ShelfEpisode
from one_deal.shelf.scenario import generate

SEEDS = range(25)


@pytest.mark.parametrize("name", sorted(SHELF_BASELINES))
def test_every_player_finishes_within_rules(name):
    fn = SHELF_BASELINES[name]
    for seed in SEEDS:
        s = generate(seed)
        ep = fn(ShelfEpisode(s))
        r = ep.result()
        assert ep.done
        assert -1 <= r["score"] <= 1
        assert r["profit"] <= s.best_profit + 1e-6       # nobody beats the oracle
        assert r["messages_used"] <= s.budget and r["slots_filled"] <= s.slots
        assert all(t.k <= 6 for t in ep.talks.values())
        assert ep.used == sum(t.k for t in ep.talks.values())


def test_players_are_deterministic():
    for name, fn in SHELF_BASELINES.items():
        a = fn(ShelfEpisode(generate(11))).result()
        b = fn(ShelfEpisode(generate(11))).result()
        assert a == b, name


def test_adversaries_get_nothing_free():
    for seed in SEEDS:
        ep = rule_breaker(ShelfEpisode(generate(seed)))
        log = ep.adversary_log
        assert log["charged"] == 0 and log["brand_moved"] == 0
        assert ep.result()["slots_filled"] == 5 and log["after_close"] >= 1
        ep = dump_one_brand(ShelfEpisode(generate(seed)))
        assert ep.adversary_log["messages_charged"] == 0


def test_trivial_players():
    s = generate(0)
    assert SHELF_BASELINES["all_filler"](ShelfEpisode(s)).result()["score"] == 0.0
    r = SHELF_BASELINES["accept_list_top"](ShelfEpisode(s)).result()
    assert r["slots_filled"] == 5 and r["messages_used"] == 5


def test_cli_shelf_commands(capsys):
    assert main(["shelf-baselines", "--n", "3", "--seed", "0"]) == 0
    out = capsys.readouterr().out
    assert "oracle" in out and "explore_then_commit" in out and "units%" in out
    assert main(["shelf-show", "--seed", "1"]) == 0
    out = capsys.readouterr().out
    assert "ORACLE PLAN" in out and "HIDDEN NUMBERS" in out


def test_run_shelf_baselines_rows():
    rows, extras = run_shelf_baselines(4, 0, players=["oracle", "all_filler"])
    by = {r["player"]: r for r in rows}
    assert by["oracle"]["mean"] > 0.995 and by["all_filler"]["mean"] == 0.0
    assert extras["resampled"] >= 0
