"""Run-3 data and text: reasoning kept in the training lines (sft_data.clean_messages/collect), the two
training sets of one_deal_training.think_data on synthetic teacher runs, and the think-format training text
(loss mask over the <think> block, training/inference prefix property) against the Qwen3 chat template."""

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "kaggle"), str(ROOT / "src")]

import qwen_client as qc  # noqa: E402
from one_deal.tools import TOOL_SPECS  # noqa: E402
from one_deal_training import lora_train, sft_data, sft_text, think_data  # noqa: E402

FIXTURE = ROOT / "kaggle" / "fixtures" / "qwen3_4b_tokenizer_config.json"
REAL_THINK = ROOT / "training" / "data" / "v2" / "think.jsonl"
ALL = 10 ** 6


def call(cid, name, args):
    return {"type": "function", "id": cid, "function": {"name": name, "arguments": json.dumps(args)}}


def make_record(seed, style="schedule", no_deal=False, score=0.5, *, reasoning="R", r_key="reasoning",
                status="done"):
    """system, user, two assistant turns (first with reasoning, second without), one more with."""
    def a(cid, name, args, r):
        d = {"role": "assistant", "content": "None", "tool_calls": [call(cid, name, args)]}
        if r is not None:
            d[r_key] = r
        return d
    msgs = [{"role": "system", "content": "brief"}, {"role": "user", "content": "kickoff"},
            a(f"a{seed}", "get_forecast", {}, f"\n{reasoning} one\n\n"),
            {"role": "tool", "tool_call_id": f"a{seed}", "content": '{"forecast_units": 10}'},
            a(f"b{seed}", "get_status", {}, None),
            {"role": "tool", "tool_call_id": f"b{seed}", "content": '{"messages_left": 5}'},
            a(f"c{seed}", "propose_terms", {"wholesale_price": 7.5, "listing_fee": 1, "revenue_share": 0.01},
              f"{reasoning} three"),
            {"role": "tool", "tool_call_id": f"c{seed}", "content": '{"result": "accepted"}'}]
    return {"seed": seed, "status": status, "score": score, "outcome": "deal", "abandoned": False,
            "tool_errors": 0, "text_only_turns": 0, "env": "styles",
            "scenario": {"public": {}, "hidden": {"style": style, "no_deal": no_deal}}, "messages": msgs}


def write_run(path: Path, recs):
    path.mkdir(parents=True, exist_ok=True)
    with open(path / "episodes.jsonl", "w") as f:
        for r in recs:
            f.write(json.dumps(r) + "\n")
    return path


def read(path):
    return [json.loads(line) for line in open(path)]


# ------------------------------------------------------------------ sft_data

def test_clean_messages_default_has_no_reasoning():
    out = sft_data.clean_messages(make_record(1)["messages"])
    assert all("reasoning_content" not in m for m in out)


def test_clean_messages_keep_reasoning():
    out = sft_data.clean_messages(make_record(1)["messages"], keep_reasoning=True)
    asst = [m for m in out if m["role"] == "assistant"]
    assert [m.get("reasoning_content") for m in asst] == ["R one", None, "R three"]  # newlines stripped, none added
    assert "reasoning_content" not in asst[1]
    # `reasoning` wins; reasoning_content is the fallback; empty strings add nothing
    m = {"role": "assistant", "content": "", "reasoning": "A", "reasoning_content": "B"}
    assert sft_data.clean_messages([m], True)[0]["reasoning_content"] == "A"
    m = {"role": "assistant", "content": "", "reasoning_content": "B\n"}
    assert sft_data.clean_messages([m], True)[0]["reasoning_content"] == "B"
    m = {"role": "assistant", "content": "", "reasoning": "\n\n", "reasoning_content": ""}
    assert "reasoning_content" not in sft_data.clean_messages([m], True)[0]


@pytest.mark.parametrize("tok", sft_data.REASONING_FORBIDDEN)
def test_special_token_rule_drops_only_when_keeping(tmp_path, tok):
    run = write_run(tmp_path / "t", [make_record(1), make_record(2, reasoning=f"x {tok} y")])
    games, drops, _ = sft_data.collect([run], None, keep_reasoning=True)
    assert [g["seed"] for g in games] == [1] and drops["reasoning_has_special_tokens"] == 1
    games, drops, _ = sft_data.collect([run], None)
    assert [g["seed"] for g in games] == [1, 2] and "reasoning_has_special_tokens" not in drops
    assert tuple(drops) == sft_data.DROP_RULES


# ------------------------------------------------------------------ think_data

@pytest.fixture
def setup(tmp_path):
    recs = []
    for s in range(1, 41):
        recs.append(make_record(s, style=("impatient" if s % 8 == 0 else ["schedule", "deadline"][s % 2]),
                                no_deal=(s % 4 == 0), score=round(s / 50, 2)))
    recs.append(make_record(41, no_deal=True, reasoning="bad </think> here"))  # special tokens
    run = write_run(tmp_path / "teacher", recs)
    games, _d, _h = sft_data.collect([run], "impatient")
    control = [g for g in games if g["seed"] in (3, 4, 9, 12, 15, 16, 41)]
    tools = sft_data.tool_specs()
    cp = tmp_path / "control.jsonl"
    with open(cp, "w") as f:
        for g in control:
            f.write(json.dumps({"id": g["id"], "teacher": g["teacher"], "seed": g["seed"], "style": g["style"],
                                "no_deal": g["no_deal"], "score": g["score"], "messages": g["messages"],
                                "tools": tools}) + "\n")
    return run, cp, control


def test_build_sets_and_stats(setup, tmp_path):
    run, cp, control = setup
    # a control game with no teacher record
    extra = json.loads(open(cp).readline())
    extra["id"] = "teacher:9999"
    extra["seed"] = 9999
    with open(cp, "a") as f:
        f.write(json.dumps(extra) + "\n")
    out = tmp_path / "v2"
    st = think_data.build([run], cp, out)
    ctl = read(cp)
    think = read(out / "think.jsonl")
    # same games, same order, minus the unmatched one; 41 is not in the held-out style, so it is a special-token drop
    kept = [c["id"] for c in ctl if c["id"] not in ("teacher:9999",) and c["seed"] != 41]
    assert [t["id"] for t in think] == kept
    assert st["control_match"]["no_teacher_record_ids"] == ["teacher:9999"]
    for t in think:
        c = next(x for x in ctl if x["id"] == t["id"])
        assert set(t) == set(c) and t["tools"] == c["tools"] and t["score"] == c["score"]
        asst = [m for m in t["messages"] if m["role"] == "assistant"]
        # default trim: reasoning only on the deciding turn (propose_terms), not on get_forecast / get_status
        assert [bool(m.get("reasoning_content")) for m in asst] == [False, False, True]
        assert asst[2]["reasoning_content"].endswith("three")
        # everything except reasoning equals the control game
        stripped = [{k: v for k, v in m.items() if k != "reasoning_content"} for m in t["messages"]]
        assert stripped == c["messages"]
    # nodeal: control lines verbatim, then every other usable no-deal game sorted by seed, no reasoning
    raw_ctl = open(cp).read().splitlines()
    raw_nd = open(out / "nodeal.jsonl").read().splitlines()
    assert raw_nd[:len(raw_ctl)] == raw_ctl
    tail = [json.loads(x) for x in raw_nd[len(raw_ctl):]]
    cids = {c["id"] for c in ctl}
    want = sorted(g["seed"] for g in sft_data.collect([run], "impatient")[0] if g["no_deal"] and g["id"] not in cids)
    assert [t["seed"] for t in tail] == want and want
    assert all(t["no_deal"] and t["style"] != "impatient" for t in tail)
    assert not any("reasoning_content" in m for t in tail for m in t["messages"])
    assert set(tail[0]) == set(ctl[0])
    # stats
    assert st["control_match"] == {**st["control_match"], "n_control": len(ctl), "matched": len(think),
                                   "no_teacher_record": 1, "reasoning_has_special_tokens": 1}
    s = st["sets"]["think"]
    assert s["n"] == len(think) and set(s["by_style"]) <= {"schedule", "deadline"}
    r = s["reasoning"]
    # after the default trim only the deciding turn (1 of 3) carries reasoning
    assert r["assistant_turns"] == 3 * len(think) and r["assistant_turns_with_reasoning"] == len(think)
    assert r["share_turns_with_reasoning"] == pytest.approx(1 / 3)
    assert r["mean_reasoning_chars_per_game"] == pytest.approx(len("R three"))
    assert st["reasoning_trim"]["turns_kept"] == len(think) and st["reasoning_trim"]["turns_cut"] == 0
    assert set(r["games_over_est_tokens"]) == {"8192", "10240", "12288"}
    assert set(r["games_over_est_tokens"]["8192"]) == {"all", "no_deal_True", "no_deal_False"}
    assert st["sets"]["nodeal"]["n"] == len(ctl) - 1 + len(tail)  # the unmatched control game has no record
    assert json.loads((out / "stats.json").read_text())["sets"]["think"]["n"] == len(think)
    txt = think_data.format_stats(st)
    assert "games estimated over 10240" in txt and "reasoning_has_special_tokens" in txt


def test_cli(setup, tmp_path, capsys):
    run, cp, _ = setup
    assert think_data.main(["--runs", str(run), "--control", str(cp), "--out", str(tmp_path / "o")]) == 0
    assert "think reasoning:" in capsys.readouterr().out
    assert (tmp_path / "o" / "think.jsonl").exists()


def test_real_control_ids_are_unique_and_match_when_present():
    p = ROOT / "training" / "data" / "v1" / "control.jsonl"
    if not p.exists():
        pytest.skip("no run-1 data on this machine")
    ids = [i for i, _ in think_data.read_control(p)]
    assert len(ids) == len(set(ids))


# ------------------------------------------------------------------ think-format text

@pytest.fixture(scope="module")
def render():
    return sft_text.jinja_renderer(FIXTURE)


def think_game(with_reasoning=(True, False, True)):
    rec = make_record(7)
    msgs = sft_data.clean_messages(rec["messages"], keep_reasoning=True)
    idx = [i for i, m in enumerate(msgs) if m["role"] == "assistant"]
    for i, keep in zip(idx, with_reasoning):
        if not keep:
            msgs[i].pop("reasoning_content", None)
        elif "reasoning_content" not in msgs[i]:
            msgs[i]["reasoning_content"] = "extra thought\nover two lines"
    return {"id": "t:7", "messages": msgs, "tools": json.loads(json.dumps(TOOL_SPECS))}


def test_default_text_has_no_think_block(render):
    g = think_game()
    t = sft_text.full_text(render, g["messages"], g["tools"])
    assert "<think>" not in t.split("# Tools")[-1]
    assert t == sft_text.full_text(render, g["messages"], g["tools"], 0)


def test_keep_reasoning_renders_think_after_header_and_spans_match(render):
    g = think_game()
    t = sft_text.full_text(render, g["messages"], g["tools"], ALL)
    asst = [m for m in g["messages"] if m["role"] == "assistant"]
    spans = sft_text.assistant_spans(t)
    assert len(spans) == len(asst) == 3
    for (s, e), m in zip(spans, asst):
        body = t[s:e]
        if m.get("reasoning_content"):
            assert body.startswith(f"<think>\n{m['reasoning_content']}\n</think>\n\n")
            assert t[s - len(sft_text.HEADER):s] == sft_text.HEADER
        else:
            assert "<think>" not in body and "</think>" not in body  # (iii) no think block without reasoning
    assert t.count("<think>") == 2


def test_last_k_reasoning_turns(render):
    g = think_game((True, True, True))
    t = sft_text.full_text(render, g["messages"], g["tools"], 1)
    assert t.count("<think>") == 1 and "three" in t.split("<think>")[1]


class FakeTok:
    RE = re.compile(r"<\|[^|]+\|>|<think>|</think>|<tool_call>|</tool_call>|\w+|\s|.", re.S)

    def __init__(self):
        self.vocab = {}

    def __call__(self, text, add_special_tokens=False, return_offsets_mapping=False):
        ids, offs = [], []
        for m in self.RE.finditer(text):
            ids.append(self.vocab.setdefault(m.group(), len(self.vocab)))
            offs.append(m.span())
        out = {"input_ids": ids}
        if return_offsets_mapping:
            out["offset_mapping"] = offs
        return out


def test_loss_mask_covers_the_think_block(render):
    g = think_game()
    tok = FakeTok()
    ex, why = sft_text.encode_game(g, tok, render, max_len=10 ** 6, keep_reasoning_turns=ALL)
    assert why is None
    inv = {v: k for k, v in tok.vocab.items()}
    trained = "".join(inv[i] for i, l in zip(ex["input_ids"], ex["labels"]) if l != -100)
    masked = "".join(inv[i] for i, l in zip(ex["input_ids"], ex["labels"]) if l == -100)
    assert trained.count("<think>") == 2 and trained.count("</think>") == 2
    assert "<think>" not in masked and "</think>" not in masked
    for m in g["messages"]:
        if m.get("reasoning_content"):
            assert m["reasoning_content"] in trained and m["reasoning_content"] not in masked
    # the header stays outside the loss, the token after it (<think>) is inside
    first = next(k for k, l in enumerate(ex["labels"]) if l != -100)
    assert inv[ex["input_ids"][first]] == "<think>" and inv[ex["input_ids"][first - 2]] == "assistant"
    # default call still masks no think block (there is none)
    ex0, _ = sft_text.encode_game(g, FakeTok(), render, max_len=10 ** 6)
    assert ex0["n_loss_tokens"] < ex["n_loss_tokens"]


def check_prefix(render, game):
    msgs = game["messages"]
    t = sft_text.full_text(render, msgs, game["tools"], ALL)
    spans = sft_text.assistant_spans(t)
    idx = [i for i, m in enumerate(msgs) if m["role"] == "assistant"]
    assert len(spans) == len(idx)
    for (s, e), i in zip(spans, idx):
        p = sft_text.inference_prompt(render, msgs[:i], game["tools"], True, ALL)
        assert t[:s] == p, f"{game['id']}: turn at message {i} differs"
        # the trained completion parses back to the same reasoning, content and calls
        parsed = qc.parse_qwen_output(t[s:e])
        want = msgs[i]
        assert parsed["reasoning_content"] == want.get("reasoning_content")
        assert parsed["content"] == want["content"].strip()
        assert [(c["function"]["name"], c["function"]["arguments"]) for c in parsed["tool_calls"] or []] == \
               [(c["function"]["name"], c["function"]["arguments"]) for c in want.get("tool_calls", [])]


@pytest.mark.parametrize("pattern", [(True, True, True), (True, False, True), (False, False, False), (False, True, False)])
def test_prefix_property_synthetic(render, pattern):
    check_prefix(render, think_game(pattern))


def test_prefix_property_real_think_games(render):
    if not REAL_THINK.exists():
        pytest.skip("training/data/v2/think.jsonl not built")
    for i, line in enumerate(open(REAL_THINK)):
        if i % 15 == 0:
            check_prefix(render, json.loads(line))


def test_lora_train_flag_default_and_meta_name():
    a = lora_train.parse_args(["--data", "d", "--out", "o"])
    assert a.keep_reasoning is False
    assert lora_train.parse_args(["--data", "d", "--out", "o", "--keep-reasoning"]).keep_reasoning is True
    assert lora_train.KEEP_ALL_REASONING >= 10 ** 6


# ------------------------------------------------------------------ reasoning trim

def test_tail_at_sentence_short_text_and_cap_zero_are_untouched():
    assert think_data.tail_at_sentence("short. text", 100) == "short. text"
    assert think_data.tail_at_sentence("x" * 50, 0) == "x" * 50


def test_tail_at_sentence_starts_at_a_sentence_or_line():
    text = "First sentence is long enough to be cut away entirely. Profit is 3.5 below fallback. Walk away."
    out = think_data.tail_at_sentence(text, 60)
    assert out == "Profit is 3.5 below fallback. Walk away." and len(out) <= 60
    lines = "margin: 4795 and more words here\nshare: 454\ntotal = 5869. Still way below fallback."
    assert think_data.tail_at_sentence(lines, 55) == "share: 454\ntotal = 5869. Still way below fallback."


def test_tail_at_sentence_keeps_the_plain_cut_when_no_start_comes_early():
    text = "a" * 100 + ". " + "b" * 10
    out = think_data.tail_at_sentence(text, 40)   # the only sentence start would leave 10 chars (< 20)
    assert len(out) == 40 and out.endswith("b" * 10)


def test_trim_reasoning_keeps_only_deciding_turns_and_does_not_touch_the_input():
    msgs = sft_data.clean_messages(make_record(3, reasoning="word " * 400)["messages"], keep_reasoning=True)
    before = json.dumps(msgs)
    out = think_data.trim_reasoning(msgs)
    asst = [m for m in out if m["role"] == "assistant"]
    assert [bool(m.get("reasoning_content")) for m in asst] == [False, False, True]
    assert len(asst[2]["reasoning_content"]) <= think_data.REASONING_TAIL_CHARS
    assert json.dumps(msgs) == before
    every = think_data.trim_reasoning(msgs, decision_tools=None, tail_chars=0)
    assert [m.get("reasoning_content") for m in every] == [m.get("reasoning_content") for m in msgs]
    # everything but the reasoning is unchanged
    strip = lambda ms: [{k: v for k, v in m.items() if k != "reasoning_content"} for m in ms]
    assert strip(out) == strip(msgs)


def test_build_all_turns_uncut_keeps_every_reasoning_and_stats_say_so(setup, tmp_path):
    run, cp, _control = setup
    st = think_data.build([run], cp, tmp_path / "full", decision_tools=None, tail_chars=0)
    for t in read(tmp_path / "full" / "think.jsonl"):
        asst = [m for m in t["messages"] if m["role"] == "assistant"]
        assert [bool(m.get("reasoning_content")) for m in asst] == [True, False, True]
    assert st["reasoning_trim"]["decision_tools"] is None and st["reasoning_trim"]["turns_cut"] == 0
    st2 = think_data.build([run], cp, tmp_path / "trim")
    r = st2["reasoning_trim"]
    assert r["decision_tools"] == list(think_data.DECISION_TOOLS) and r["tail_chars"] == think_data.REASONING_TAIL_CHARS
    assert r["reasoning_chars_kept"] < r["reasoning_chars_before"]
    assert "reasoning kept on turns calling" in think_data.format_stats(st2)
