"""Tests of the training-proof pipeline that need no GPU: the prompt/inference equivalence of the
training text against the Qwen3 chat template, the loss mask, the LoRA schedule, the evaluation
summary on fake run folders, and the notebook build (payload unpacks, `train_eval` imports with
no heavy dependency loaded)."""

import base64
import io
import json
import math
import py_compile
import re
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "kaggle"), str(ROOT / "src")]

import qwen_client as qc  # noqa: E402
from one_deal.tools import TOOL_SPECS  # noqa: E402
from one_deal_training import lora_train, sft_text, summary as sm  # noqa: E402

FIXTURE = ROOT / "kaggle" / "fixtures" / "qwen3_4b_tokenizer_config.json"
REAL_DATA = ROOT / "training" / "data" / "v1" / "filtered.jsonl"


def call(cid, name, args):
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def sample_game():
    """system, user, then: one call, two parallel calls, text + call, a last call; ends on a tool result."""
    m = [{"role": "system", "content": "You are the category manager.\nBe brief."},
         {"role": "user", "content": "The brand has opened. Begin when ready."},
         {"role": "assistant", "content": "", "tool_calls": [call("a", "get_forecast", {})]},
         {"role": "tool", "tool_call_id": "a", "content": '{"forecast_units": 2500}'},
         {"role": "assistant", "content": "", "tool_calls": [call("b", "get_status", {}),
                                                              call("c", "profit_calculator", {"wholesale_price": 7.5, "listing_fee": 100, "revenue_share": 0.02})]},
         {"role": "tool", "tool_call_id": "b", "content": '{"messages_left": 6}'},
         {"role": "tool", "tool_call_id": "c", "content": '{"profit": 6400}'},
         {"role": "assistant", "content": "Let me ask about volume.", "tool_calls": [call("d", "ask_brand", {"topic": "volume"})]},
         {"role": "tool", "tool_call_id": "d", "content": '{"reply": "We plan 2,500 units \\u00e9"}'},
         {"role": "assistant", "content": "", "tool_calls": [call("e", "propose_terms", {"wholesale_price": 7.6, "listing_fee": 1800, "revenue_share": 0.04})]},
         {"role": "tool", "tool_call_id": "e", "content": '{"result": "accepted", "talks_ended": true}'}]
    return {"id": "t:1", "messages": m, "tools": json.loads(json.dumps(TOOL_SPECS))}


@pytest.fixture(scope="module")
def render():
    return sft_text.jinja_renderer(FIXTURE)


def games_to_check():
    gs = [sample_game()]
    if REAL_DATA.exists():
        with open(REAL_DATA) as f:
            gs += [json.loads(next(f)) for _ in range(8)]
    return gs


# ------------------------------------------------------------------ template facts

def test_enable_thinking_true_leaves_plain_generation_prompt(render):
    g = sample_game()
    conv = sft_text.template_messages(g["messages"][:2])
    p_true = render(conv, g["tools"], enable_thinking=True, add_generation_prompt=True)
    p_false = render(conv, g["tools"], enable_thinking=False, add_generation_prompt=True)
    assert p_true.endswith("<|im_start|>assistant\n") and "<think>" not in p_true.split("# Tools")[-1]
    assert p_false.endswith("<|im_start|>assistant\n<think>\n\n</think>\n\n")
    assert p_false.startswith(p_true)


def test_template_trap_last_assistant_message_gets_empty_think(render):
    g = sample_game()
    conv = sft_text.template_messages(g["messages"][:4] + [{"role": "assistant", "content": "x",
                                                            "tool_calls": [call("z", "get_status", {})]}])
    t = render(conv, g["tools"], enable_thinking=True, add_generation_prompt=False)
    assert t.count("<think>\n\n</think>\n\n") == 1  # only on the last assistant turn
    with pytest.raises(ValueError):
        sft_text.full_text(render, g["messages"][:4] + [conv[-1]], g["tools"])


# ------------------------------------------------------------------ render equivalence

@pytest.mark.parametrize("game", games_to_check(), ids=lambda g: g["id"])
def test_full_render_prefix_equals_inference_prompt(render, game):
    text = sft_text.full_text(render, game["messages"], game["tools"])
    spans = sft_text.assistant_spans(text)
    idx = [i for i, m in enumerate(game["messages"]) if m["role"] == "assistant"]
    assert len(spans) == len(idx) >= 2
    for (start, end), i in zip(spans, idx):
        prompt = sft_text.inference_prompt(render, game["messages"][:i], game["tools"], enable_thinking=True)
        assert text[:start] == prompt, f"turn at message {i} differs"
        # and the trained completion parses back to the same turn
        parsed = qc.parse_qwen_output(text[start:end])
        want = game["messages"][i]
        assert [(c["function"]["name"], c["function"]["arguments"]) for c in parsed["tool_calls"] or []] == \
               [(c["function"]["name"], c["function"]["arguments"]) for c in want.get("tool_calls", [])]
        assert parsed["content"] == want["content"].strip()
        assert parsed["reasoning_content"] is None
        assert text[start:end].endswith("<|im_end|>")


def test_arguments_in_history_match_what_the_client_stores(render):
    """Training text and inference history both carry json.dumps(args) with default separators."""
    parsed = qc.parse_qwen_output('<tool_call>\n{"name": "propose_terms", "arguments": {"a": 1.5, "b": 2}}\n</tool_call>')
    assert parsed["tool_calls"][0]["function"]["arguments"] == json.dumps({"a": 1.5, "b": 2})
    from one_deal_training.sft_data import clean_messages
    cm = clean_messages([{"role": "assistant", "content": None, "tool_calls": [
        {"function": {"name": "x", "arguments": '{"a":1.5,"b":2}'}}]}])
    assert cm[0]["tool_calls"][0]["function"]["arguments"] == json.dumps({"a": 1.5, "b": 2})


# ------------------------------------------------------------------ mask builder

class FakeTok:
    """Splits into special tokens (<|...|>), words, single whitespace and single other characters."""
    RE = re.compile(r"<\|[^|]+\|>|<tool_call>|</tool_call>|\w+|\s|.", re.S)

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


def test_mask_covers_exactly_assistant_turns(render):
    g = sample_game()
    tok = FakeTok()
    ex, why = sft_text.encode_game(g, tok, render, max_len=100000)
    assert why is None
    text = sft_text.full_text(render, g["messages"], g["tools"])
    inv = {v: k for k, v in tok.vocab.items()}
    ids, labels = ex["input_ids"], ex["labels"]
    assert len(ids) == len(labels) == ex["n_tokens"]
    # every labelled token equals its input id; others are -100
    assert all(l == -100 or l == i for i, l in zip(ids, labels))
    trained = "".join(inv[i] for i, l in zip(ids, labels) if l != -100)
    expected = "".join(text[s:e] for s, e in sft_text.assistant_spans(text))
    assert trained == expected
    # the header, the user turns, tool responses, the system block and the "\n" after <|im_end|> are masked
    masked = "".join(inv[i] for i, l in zip(ids, labels) if l == -100)
    assert "<|im_start|>" in masked and "<tool_response>" in masked and "# Tools" in masked
    assert trained.count("<|im_end|>") == 4 and masked.count("<|im_end|>") == len(re.findall(r"<\|im_end\|>", text)) - 4
    assert "assistant" not in trained.replace("<tool_call>", "")  # no assistant header inside the loss
    # first labelled token follows an assistant header
    first = next(k for k, l in enumerate(labels) if l != -100)
    assert "".join(inv[i] for i in ids[first - 2:first]) == "assistant\n"


def test_labels_from_offsets_unit():
    ids = list(range(8))
    offs = [(0, 2), (2, 4), (4, 6), (6, 8), (8, 10), (10, 12), (12, 14), (14, 16)]
    assert sft_text.labels_from_offsets(ids, offs, [(4, 8), (12, 16)]) == [-100, -100, 2, 3, -100, -100, 6, 7]
    assert sft_text.labels_from_offsets(ids, offs, []) == [-100] * 8
    with pytest.raises(ValueError):
        sft_text.labels_from_offsets(ids, offs[:-1], [])


def test_encode_game_skips_long_and_assistant_final(render):
    g = sample_game()
    ex, why = sft_text.encode_game(g, FakeTok(), render, max_len=50)
    assert ex is None and why == "too_long"
    g2 = dict(g, messages=g["messages"][:-1])
    ex, why = sft_text.encode_game(g2, FakeTok(), render, max_len=100000)
    assert ex is None and why == "ends_on_assistant"


# ------------------------------------------------------------------ training schedule helpers

def test_schedule_and_plan():
    assert lora_train.steps_per_epoch(425, 8) == 54 and lora_train.total_steps(425, 3, 8) == 162
    assert lora_train.total_steps(16, 5, 2, max_steps=30) == 30 and lora_train.total_steps(16, 1, 2, max_steps=30) == 8
    total, base = 162, 2e-4
    lrs = [lora_train.lr_at(s, total, base, 0.03) for s in range(total)]
    warm = math.ceil(0.03 * total)
    assert lrs[0] == pytest.approx(base / warm) and lrs[warm - 1] == pytest.approx(base)
    assert max(lrs) == pytest.approx(base) and lrs[-1] < base * 0.01
    assert all(a >= b - 1e-15 for a, b in zip(lrs[warm - 1:], lrs[warm:]))
    o1, o2 = lora_train.epoch_order(10, 1, 0), lora_train.epoch_order(10, 2, 0)
    assert sorted(o1) == list(range(10)) and o1 != o2 and o1 == lora_train.epoch_order(10, 1, 0)
    assert [len(x) for x in lora_train.groups(list(range(10)), 4)] == [4, 4, 2]


def test_log_line_roundtrip(tmp_path):
    p = tmp_path / "train_log.txt"
    p.write_text("# start\n" + lora_train.log_line(1, 160, 1, 1.2345, 1e-5, 900, 12.0, 0) + "\n"
                 + lora_train.log_line(20, 160, 1, 0.8, 2e-4, 18000, 300.0, 1) + "\nsaved x\n")
    assert lora_train.parse_log(p) == [(1, 1.2345), (20, 0.8)]


# ------------------------------------------------------------------ summary on fake run folders

def rec(seed, style, no_deal, score, status="done", abandoned=False, reason=None, terr=0):
    return {"seed": seed, "status": status, "score": score if status != "error" else None, "abandoned": abandoned,
            "abandon_reason": reason, "final_terms": None if score == 0 else {"x": 1}, "tool_calls_total": 5,
            "tool_errors": terr, "text_only_turns": 0,
            "scenario": {"hidden": {"style": style, "no_deal": no_deal, "best_gain": 0 if no_deal else 5}},
            "messages": []}


def write_arm(work, env, arm, shards):
    for j, recs in enumerate(shards):
        d = Path(work) / env / arm / f"shard{j}"
        d.mkdir(parents=True)
        (d / "episodes.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs))
        (d / "config.json").write_text(json.dumps({"env": env}))


def test_summary_on_fake_runs(tmp_path):
    fl = [rec(0, "impatient", False, 0.8), rec(2, "schedule", False, 0.6), rec(4, "deadline", True, 1.0)]
    fr = [rec(1, "impatient", False, 0.4), rec(3, "schedule", True, 0.0, abandoned=True, reason="text_only"),
          rec(5, "anchored", False, None, status="error")]
    write_arm(tmp_path, "styles", "filtered", [fl, fr])
    ctl = [rec(i, st, nd, 0.2) for i, (st, nd) in enumerate([("impatient", False), ("schedule", False), ("deadline", True),
                                                             ("impatient", False), ("schedule", True), ("anchored", False)])]
    write_arm(tmp_path, "styles", "control", [ctl[:3], ctl[3:]])
    # a training run
    td = tmp_path / "train" / "filtered"
    td.mkdir(parents=True)
    (td / "train_log.txt").write_text(lora_train.log_line(1, 20, 1, 1.5, 1e-5, 10, 1.0, 0) + "\n"
                                      + lora_train.log_line(20, 20, 3, 0.5, 1e-6, 99, 9.0, 0) + "\n")
    (td / "train_meta.json").write_text(json.dumps({"steps_done": 20, "total_steps": 20, "n_games": 100}))
    s = sm.summarize(tmp_path, ["filtered", "control"], ["styles", "shelf"], "impatient",
                     train_dirs={"filtered": td}, versions={"vllm": "x"}, timings={"total": 1.0}, errors=["e1"])
    f = s["results"]["styles"]["filtered"]
    assert f["n_seeds"] == 6 and f["n_scored"] == 5 and f["errors"] == 1 and f["abandoned"] == 1
    assert f["abandoned_by_reason"] == {"text_only": 1}
    assert f["mean"] == pytest.approx((0.8 + 0.6 + 1.0 + 0.4 + 0.0) / 5)
    assert f["heldout"]["n"] == 2 and f["heldout"]["mean"] == pytest.approx(0.6)
    assert f["no_deal_instances"]["n"] == 2 and f["deal_instances"]["n"] == 3
    assert f["no_deal_instances"]["mean"] == pytest.approx(0.5)
    assert f["by_style"]["schedule"]["n"] == 2 and f["trained_styles"]["n"] == 3
    assert s["results"]["styles"]["control"]["mean"] == pytest.approx(0.2)
    assert s["paired"]["styles"]["filtered-control"]["n"] == 5
    assert s["paired"]["styles"]["filtered-control"]["mean"] == pytest.approx(
        ((0.8 + 0.6 + 1.0 + 0.4 + 0.0) - 5 * 0.2) / 5)
    assert "shelf" in s["results"] and s["results"]["shelf"] == {}
    assert s["training"]["filtered"]["first"] == (1, 1.5) and s["training"]["filtered"]["last"] == (20, 0.5)
    assert s["versions"] == {"vllm": "x"} and s["stage_errors"] == ["e1"]
    assert "filtered" in sm.format_summary(s)
    d = sm.merge_shards(tmp_path, "styles", "filtered")
    assert len((d / "episodes.jsonl").read_text().splitlines()) == 6 and (d / "config.json").exists()
    json.dumps(s, default=str)


# ------------------------------------------------------------------ notebook build

NEW_FILES = ["kaggle/train_eval.py", "kaggle/build_train_eval.py", "scripts/build_sft_data.py",
             "src/one_deal_training/__init__.py", "src/one_deal_training/sft_data.py",
             "src/one_deal_training/sft_text.py", "src/one_deal_training/lora_train.py",
             "src/one_deal_training/summary.py", "src/one_deal_training/merge.py"]


@pytest.mark.parametrize("rel", NEW_FILES)
def test_py_compile(rel, tmp_path):
    py_compile.compile(str(ROOT / rel), cfile=str(tmp_path / "x.pyc"), doraise=True)


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    if not (ROOT / "training/data/v1/filtered.jsonl").exists():
        pytest.skip("training/data/v1 not built")
    sys.path.insert(0, str(ROOT / "kaggle"))
    import build_train_eval as bte
    out = tmp_path_factory.mktemp("nb")
    nb, meta, commit = bte.build_notebook(out_dir=out)
    return nb, meta, bte


def test_notebook_and_payload(built, tmp_path):
    nb_path, meta_path, bte = built
    meta = json.loads(meta_path.read_text())
    assert meta["id"] == "shlydv/one-deal-train-eval" and meta["is_private"] and meta["enable_gpu"] \
        and meta["enable_internet"] and meta["code_file"] == "02_train_eval.ipynb"
    nb = json.loads(nb_path.read_text())
    src = ["".join(c["source"]) for c in nb["cells"]]
    for code in (s for c, s in zip(nb["cells"], src) if c["cell_type"] == "code"):
        compile(code.replace("__PAYLOAD__", ""), "cell", "exec")  # every code cell is valid Python
    unpack = next(s for s in src if s.startswith("# CELL 3"))
    payload = re.search(r'PAYLOAD = "([^"]+)"', unpack).group(1)
    assert "BUDGET_MIN = 510" in src[1]
    with tarfile.open(fileobj=io.BytesIO(base64.b64decode(payload)), mode="r:gz") as tf:
        names = tf.getnames()
        tf.extractall(tmp_path / "repo", filter="data")
    for need in ("kaggle/qwen_client.py", "kaggle/train_eval.py", "training/data/v1/filtered.jsonl",
                 "training/data/v1/control.jsonl", "src/one_deal/agent.py", "src/one_deal/styles/env.py",
                 "src/one_deal/shelf/env.py", "src/one_deal_training/lora_train.py",
                 "kaggle/fixtures/qwen3_4b_tokenizer_config.json"):
        assert need in names, need
    assert not any(n.startswith("/") or ".." in n for n in names)
    # import in a clean interpreter: no heavy dependency is imported at module level
    code = ("import sys; sys.path[:0] = [%r, %r]\n"
            "import train_eval, one_deal_training.lora_train, one_deal_training.sft_text, one_deal_training.summary\n"
            "bad = [m for m in ('torch', 'transformers', 'peft', 'vllm', 'numpy') if m in sys.modules]\n"
            "assert not bad, bad\n"
            "print('import ok', len(train_eval.ARMS))") % (str(tmp_path / "repo/src"), str(tmp_path / "repo/kaggle"))
    p = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, cwd=str(tmp_path))
    assert p.returncode == 0 and "import ok 4" in p.stdout, p.stderr
    # the stages can be constructed from the unpacked repo and see the data
    code2 = ("import sys, time; sys.path[:0] = [%r, %r]\nimport train_eval\n"
             "c = train_eval.Ctx(work=%r, repo=%r, start=time.time(), budget_min=510, commit='x', n_gpus=2,"
             " vllm_ok=True, torch_ok=True, versions={})\n"
             "assert (c.data_dir / 'filtered.jsonl').exists() and (c.data_dir / 'control.jsonl').exists()\n"
             "print('ctx ok', c.gpus)") % (str(tmp_path / "repo/src"), str(tmp_path / "repo/kaggle"),
                                          str(tmp_path / "w"), str(tmp_path / "repo"))
    p = subprocess.run([sys.executable, "-I", "-c", code2], capture_output=True, text=True, cwd=str(tmp_path))
    assert p.returncode == 0 and "ctx ok [0, 1]" in p.stdout, p.stderr


def test_notebook_build_is_reproducible(built, tmp_path):
    _, _, bte = built
    assert bte.make_payload() == bte.make_payload()
