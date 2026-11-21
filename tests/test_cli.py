from one_deal import cli
from one_deal.scenario import K


def test_show_prints_brief(capsys):
    assert cli.main(["show", "--seed", "7"]) == 0
    out = capsys.readouterr().out
    assert "category manager" in out and "U_R = Q*(p - w) + r*p*Q + F" in out


def test_play_reveals_hidden_at_end():
    lines = iter(['hello {"action":"ask","topic":"volume"}', "garbage", '{"action":"accept"}'])
    out = []
    ep = cli.play(7, inp=lambda _: next(lines), out=out.append)
    text = "\n".join(out)
    assert ep.done and "SCORE:" in text and "HIDDEN NUMBERS" in text
    assert f"{ep.s.c:.2f}" in text and f"{ep.s.V_B:,.0f}" in text


def test_play_eof_ends_episode():
    def inp(_):
        raise EOFError
    ep = cli.play(3, inp=inp, out=lambda *_: None)
    assert ep.done and ep.k == K and ep.deal is None


def test_baselines_table_small():
    rows, n_nodeal, counts = cli.run_baselines(40, 0)
    assert [r["baseline"] for r in rows] == ["accept_list", "always_walk", "price_haggler",
                                             "lowball_accept", "ladder", "restructurer", "extrapolator",
                                             "tone_reader", "oracle"]
    table = cli.format_table(rows, 40, 0, n_nodeal, counts)
    assert "oracle" in table and sum(counts.values()) == 40
