"""The run-3 stages of kaggle/think.py against a local stub completions server (no GPU, no vLLM, no network):
arms and sampling, per-arm training flags, the smoke test (longest games first, max-len retry, reasoning
round-trip), evaluation settings, halt semantics, reports and finalize."""

import json
import re
import sys
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "kaggle"), str(ROOT / "src")]

import think as tk  # noqa: E402
import train_eval as te  # noqa: E402
from one_deal.tools import TOOL_SPECS  # noqa: E402
from one_deal_training import sft_data, sft_text  # noqa: E402

CALL = '<tool_call>\n{"name": "get_status", "arguments": {}}\n</tool_call>'
THINK_CALL = "<think>\nthe stub thinks\n</think>\n\n" + CALL


class Stub:
    def __init__(self, text=THINK_CALL):
        outer = self
        self.seen = []  # (model, temperature)
        self.prompts = []
        self.text = text

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.seen.append((body["model"], body.get("temperature")))
                outer.prompts.append((body["model"], body.get("prompt")))
                data = json.dumps({"choices": [{"text": outer.text, "finish_reason": "stop"}],
                                   "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()


@pytest.fixture
def stub():
    s = Stub()
    yield s
    s.close()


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


def game_line(seed, words, no_deal=False, reasoning=True):
    def a(cid, name, args, r):
        d = {"role": "assistant", "content": "", "tool_calls": [{"id": cid, "type": "function", "function": {
            "name": name, "arguments": json.dumps(args)}}]}
        if r:
            d["reasoning_content"] = " ".join(["w"] * words)
        return d
    msgs = [{"role": "system", "content": "brief"}, {"role": "user", "content": "kickoff"},
            a(f"a{seed}", "get_forecast", {}, reasoning),
            {"role": "tool", "tool_call_id": f"a{seed}", "content": "{}"},
            a(f"b{seed}", "get_status", {}, reasoning),
            {"role": "tool", "tool_call_id": f"b{seed}", "content": "{}"}]
    return {"id": f"t:{seed}", "teacher": "t", "seed": seed, "style": "schedule", "no_deal": no_deal, "score": 0.5,
            "messages": msgs, "tools": json.loads(json.dumps(TOOL_SPECS))}


def write_data(d: Path, n=24):
    """think.jsonl: games of 20..20+n words of reasoning per turn; nodeal.jsonl: the same without reasoning."""
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "think.jsonl", "w") as f:
        for s in range(n):
            f.write(json.dumps(game_line(s, 20 + 7 * ((s * 5) % n))) + "\n")
    with open(d / "nodeal.jsonl", "w") as f:
        for s in range(n):
            f.write(json.dumps(game_line(s, 0, reasoning=False)) + "\n")
    (d / "stats.json").write_text(json.dumps({"sets": {"think": {"n": n}, "nodeal": {"n": n}}}))


def make_ctx(tmp_path, n_gpus=2, seeds=(0, 1, 2, 3), budget=540, data=True):
    repo = tmp_path / "repo"
    if data:
        write_data(repo / tk.DATA_DIR_REL)
    ctx = tk.make_ctx(work=tmp_path / "w", repo=repo, start=time.time(), budget_min=budget, commit="t",
                      n_gpus=n_gpus, vllm_ok=True, torch_ok=True, versions={"vllm": "0"},
                      phases=[{"env": "styles", "seeds": list(seeds), "episode_timeout": 60, "need_min": 0},
                              {"env": "one-deal", "seeds": [0, 1], "episode_timeout": 60, "need_min": 10 ** 6}],
                      fixture=str(ROOT / "kaggle" / "fixtures" / "qwen3_4b_tokenizer_config.json"))
    jr = sft_text.jinja_renderer(ctx.fixture)
    ctx.render = lambda conv, tools, enable_thinking=True: jr(conv, tools, enable_thinking=enable_thinking,
                                                              add_generation_prompt=True)
    return ctx


def attach(ctx, stub):
    ctx.servers = {g: {"proc": None, "port": stub.port, "log": "", "served": []} for g in ctx.gpus}


@pytest.fixture
def smoke_env(monkeypatch, stub):
    """Fakes for everything GPU/network: tokenizer + renderer, serving, adapter check."""
    monkeypatch.setattr(tk, "load_tokenizer", lambda: FakeTok())
    jr = sft_text.jinja_renderer(ROOT / "kaggle" / "fixtures" / "qwen3_4b_tokenizer_config.json")
    monkeypatch.setattr(sft_text, "hf_renderer", lambda tok: lambda conv, tools, enable_thinking=True,
                        add_generation_prompt=True: jr(conv, tools, enable_thinking=enable_thinking,
                                                       add_generation_prompt=add_generation_prompt))
    monkeypatch.setattr(te, "serve_lora", lambda c, gpus, ad, tag="": attach(c, stub) or True)
    monkeypatch.setattr(te, "adapters_change_output", lambda c, ad: {n: True for n in ad})
    return stub


def fake_training(monkeypatch, seen=None, fail_if=None):
    """Writes final adapters; `fail_if(name, extra)` -> True makes that arm fail (no adapter written)."""
    def run_training(c, out_root, extras, names=tk.ARMS):
        done = {}
        for n in names:
            if seen is not None:
                seen.append({"name": n, "extra": list(extras[n]), "out": out_root, "data": Path(c.data_dir),
                             "first_line": json.loads(open(Path(c.data_dir) / f"{n}.jsonl").readline())})
            if fail_if and fail_if(n, extras[n]):
                c.errors.append(f"training {n} failed")
                (out_root / n).mkdir(parents=True, exist_ok=True)
                (out_root / n / "stdout.log").write_text("CUDA out of memory\n")  # a failed run leaves its log
                continue
            d = out_root / n
            (d / "final").mkdir(parents=True)
            (d / "final" / "adapter_config.json").write_text("{}")
            (d / "final" / "adapter_model.safetensors").write_text("x")
            (d / "epoch-1").mkdir()
            (d / "epoch-1" / "adapter_model.safetensors").write_text("x")
            (d / "train_log.txt").write_text(
                "step 2/10 epoch 1 loss 1.5000 lr 1.0e-04 loss_tokens_seen 1 skipped_steps 0 elapsed_s 1\n"
                "step 10/10 epoch 2 loss 0.9000 lr 1.0e-06 loss_tokens_seen 9 skipped_steps 0 elapsed_s 9\n")
            (d / "train_meta.json").write_text(json.dumps({
                "steps_done": 10, "total_steps": 10, "skipped_steps": 0, "peak_gpu_mem_gb": 9.5, "minutes": 1.0,
                "n_games": 16, "skipped": {"too_long": 3, "ends_on_assistant": 0}, "keep_reasoning": n == "think",
                "args": {"max_len": int(extras[n][extras[n].index("--max-len") + 1])}}))
            done[n] = d / "final"
        return done
    monkeypatch.setattr(tk, "run_training", run_training)


# ---------------------------------------------------------------- settings

def test_context_arms_sampling_and_paths(tmp_path):
    ctx = make_ctx(tmp_path)
    assert [a["arm"] for a in ctx.arms] == ["think", "nodeal"] and ctx.budget_min == 540
    by = {a["arm"]: a for a in ctx.arms}
    assert by["think"]["workers"] == 12 and by["nodeal"]["workers"] == 8
    assert tk.arm_sampling(by["think"]) == {**te.SAMPLING, "keep_reasoning_turns": 99}
    assert tk.arm_sampling(by["nodeal"]) == te.SAMPLING and te.SAMPLING["keep_reasoning_turns"] == 1
    assert by["think"]["enable_thinking"] and by["nodeal"]["enable_thinking"]
    assert ctx.data_dir == ctx.repo / "training/data/v2" and tk.PAIRS == (("think", "nodeal"),)
    assert [p["env"] for p in tk.EVAL_PHASES] == ["styles", "one-deal"]
    assert tk.EVAL_PHASES[0]["seeds"] == list(range(300)) and tk.EVAL_PHASES[1]["seeds"] == list(range(100))


def test_train_extra_flags():
    t = tk.train_extra("think", 230.0, 10240)
    assert t == ["--time-limit-min", "230.0", "--keep-reasoning", "--max-len", "10240"]
    n = tk.train_extra("nodeal", 150.0, 10240)
    assert n == ["--time-limit-min", "150.0", "--max-len", "8192"] and "--keep-reasoning" not in n
    s = tk.train_extra("think", 0, 8192, smoke=True)
    assert s[:2] == ["--max-steps", "10"] and "--keep-reasoning" in s and s[s.index("--max-len") + 1] == "8192"


def test_stage_train_limits_flags_and_adapters(tmp_path, monkeypatch):
    seen = []
    fake_training(monkeypatch, seen)
    ctx = make_ctx(tmp_path)
    ctx.merged = {"think": tmp_path / "old"}
    tk.stage_train(ctx)
    by = {s["name"]: s for s in seen}
    assert by["think"]["extra"] == ["--time-limit-min", "200.0", "--keep-reasoning", "--max-len", "10240"]
    assert by["nodeal"]["extra"] == ["--time-limit-min", "200.0", "--max-len", "8192"]
    assert by["think"]["data"] == ctx.repo / "training/data/v2" and by["think"]["out"] == ctx.work / "train"
    assert set(ctx.adapters) == {"think", "nodeal"} and ctx.merged == {}
    assert tk.th(ctx)["train_limits_min"] == {"think": 200.0, "nodeal": 200.0}


def test_stage_train_keeps_room_for_eval_and_single_gpu(tmp_path, monkeypatch):
    seen = []
    fake_training(monkeypatch, seen)
    ctx = make_ctx(tmp_path, budget=300)  # 300 - 25 - 150 = 125 min before the reserve and the eval time
    tk.stage_train(ctx)
    lim = tk.th(ctx)["train_limits_min"]
    assert lim["think"] == pytest.approx(125, abs=0.5) and lim["nodeal"] == pytest.approx(125, abs=0.5)
    ctx1 = make_ctx(tmp_path / "one", n_gpus=1)
    tk.stage_train(ctx1)
    assert tk.th(ctx1)["train_limits_min"] == {"think": 100.0, "nodeal": 100.0}  # one GPU: half of 200 and 200
    with pytest.raises(RuntimeError, match="training"):
        tk.stage_train(make_ctx(tmp_path / "short", budget=190))


# ---------------------------------------------------------------- smoke

def test_smoke_passes_longest_first_and_reasoning_roundtrips(tmp_path, monkeypatch, smoke_env):
    ctx = make_ctx(tmp_path)
    saved = dict(ctx.adapters)
    seen = []
    fake_training(monkeypatch, seen)
    ctx.stage("smoke", lambda: tk.stage_smoke(ctx))
    assert ctx.halted is None, ctx.halted
    assert ctx.smoke["passed"] is True and ctx.smoke["serve_mode"] == "lora"
    assert not (ctx.work / "smoke_failure.txt").exists() and (ctx.work / "smoke_result.json").exists()
    by = {s["name"]: s for s in seen}
    assert by["think"]["data"] == ctx.work / "smoke" / "data" == by["nodeal"]["data"]
    assert by["think"]["extra"][:2] == ["--max-steps", "10"] and "--keep-reasoning" in by["think"]["extra"]
    assert "--keep-reasoning" not in by["nodeal"]["extra"]
    # smoke data: the longest games first
    info = ctx.smoke["smoke_data"]
    assert info["think"]["n_games"] == 16 and info["think"]["tokens"] == sorted(info["think"]["tokens"], reverse=True)
    assert info["think"]["tokens"][0] == max(
        sft_text.encode_game(g, FakeTok(), ctx.render and sft_text.jinja_renderer(ctx.fixture), 10 ** 9, tk.KEEP_ALL)[0]["n_tokens"]
        for g in sft_text.read_games(ctx.repo / tk.DATA_DIR_REL / "think.jsonl"))
    assert by["think"]["first_line"]["id"] == "t:%d" % max(range(24), key=lambda s: (s * 5) % 24)
    assert ctx.data_dir == ctx.repo / tk.DATA_DIR_REL and ctx.adapters == saved  # restored
    assert tk.th(ctx)["max_len"] == 10240 and tk.th(ctx)["max_len_decision"]["max_len"] == 10240
    # both smoke adapters were served and played; think's games carry reasoning
    for arm in ("think", "nodeal"):
        assert (ctx.work / "smoke/runs/styles" / arm / "shard0/episodes.jsonl").exists()
        assert ctx.smoke[arm]["tool_calls"] > 0
    assert ctx.smoke["think"]["turns_with_reasoning"] > 0 and ctx.smoke["think"]["reasoning_share"] > 0
    assert not (ctx.work / "smoke/runs/styles/think/shard1").exists()  # one GPU


def test_smoke_halts_without_reasoning_from_the_server(tmp_path, monkeypatch, smoke_env):
    smoke_env.text = CALL
    ctx = make_ctx(tmp_path)
    fake_training(monkeypatch)
    ctx.stage("smoke", lambda: tk.stage_smoke(ctx))
    assert ctx.halted and "reasoning_content" in ctx.halted and ctx.smoke["passed"] is False
    assert ctx.smoke["think"]["turns_with_reasoning"] == 0
    ran = []
    ctx.stage("train", lambda: ran.append(1))
    assert not ran


def test_smoke_retries_think_at_8192_and_train_uses_it(tmp_path, monkeypatch, smoke_env):
    seen = []
    fake_training(monkeypatch, seen, fail_if=lambda n, ex: n == "think" and "10240" in ex)
    ctx = make_ctx(tmp_path)
    ctx.stage("smoke", lambda: tk.stage_smoke(ctx))
    assert ctx.halted is None, ctx.halted
    dec = ctx.smoke["max_len_decision"]
    assert dec["max_len"] == 8192 and dec["first_try"] == 10240 and tk.th(ctx)["max_len"] == 8192
    think_runs = [s for s in seen if s["name"] == "think"]
    assert len(think_runs) == 2 and "8192" in think_runs[1]["extra"] and "10240" in think_runs[0]["extra"]
    assert ctx.smoke["smoke_data"]["think"]["max_len"] == 8192
    assert (ctx.work / "smoke/train/think_maxlen10240_failed").exists()
    seen.clear()
    fake_training(monkeypatch, seen)
    tk.stage_train(ctx)
    assert {s["name"]: s["extra"] for s in seen}["think"][-2:] == ["--max-len", "8192"]
    tk.finalize(ctx)
    data = json.loads((ctx.work / "summary.json").read_text())
    assert data["max_len_decision"]["max_len"] == 8192 and data["think_run"]["max_len"] == 8192


def test_smoke_halts_when_think_fails_twice(tmp_path, monkeypatch, smoke_env):
    fake_training(monkeypatch, fail_if=lambda n, ex: n == "think")
    ctx = make_ctx(tmp_path)
    ctx.stage("smoke", lambda: tk.stage_smoke(ctx))
    assert ctx.halted and "smoke test failed" in ctx.halted and "think" in ctx.halted
    assert (ctx.work / "smoke_failure.txt").read_text().strip()


def test_smoke_halts_without_tokenizer_or_data(tmp_path, monkeypatch, smoke_env):
    ctx = make_ctx(tmp_path, data=False)
    fake_training(monkeypatch)
    ctx.stage("smoke", lambda: tk.stage_smoke(ctx))
    assert ctx.halted and "smoke test failed" in ctx.halted


def test_smoke_unapplied_adapters_fail(tmp_path, monkeypatch, smoke_env):
    monkeypatch.setattr(te, "adapters_change_output", lambda c, ad: {n: False for n in ad})
    ctx = make_ctx(tmp_path)
    fake_training(monkeypatch)
    ctx.stage("smoke", lambda: tk.stage_smoke(ctx))
    assert ctx.halted and "not applied" in ctx.halted


def test_longest_first_unit():
    jr = sft_text.jinja_renderer(ROOT / "kaggle" / "fixtures" / "qwen3_4b_tokenizer_config.json")
    games = [game_line(i, w) for i, w in enumerate([10, 400, 50, 90000, 200])]
    top, toks, too_long = tk.longest_first(games, FakeTok(), jr, 5000, tk.KEEP_ALL, n=3)
    assert [g["seed"] for g in top] == [1, 4, 2] and toks == sorted(toks, reverse=True) and too_long == 1
    assert all(t <= 5000 for t in toks)


# ---------------------------------------------------------------- evaluation

def test_eval_models_sampling_workers_and_priority(tmp_path, stub):
    ctx = make_ctx(tmp_path)
    ctx.adapters = {n: tmp_path / n for n in ("think", "nodeal")}
    attach(ctx, stub)
    ctx.stage("eval", lambda: tk.stage_eval(ctx))
    assert not ctx.errors, ctx.errors
    assert {m for m, _t in stub.seen} == {"think", "nodeal"} and {t for _m, t in stub.seen} == {0.6}
    assert sorted(p.name for p in (ctx.runs_dir / "styles").iterdir()) == ["nodeal", "think"]
    assert not (ctx.runs_dir / "one-deal").exists()  # need_min not met in this test's phases
    cfgs = {a: json.loads((ctx.runs_dir / "styles" / a / "shard0" / "config.json").read_text())
            for a in ("think", "nodeal")}
    assert cfgs["think"]["sampling"]["keep_reasoning_turns"] == 99 and cfgs["nodeal"]["sampling"]["keep_reasoning_turns"] == 1
    assert all(c["enable_thinking"] is True and c["sampling"]["temperature"] == 0.6 for c in cfgs.values())
    assert sorted(ctx.phase_log[0]) == ["end_min", "env", "start_min"] and ctx.phase_log[1].get("skipped")
    # think's second request carries the reasoning of the first turn in the history
    think_prompts = [p for m, p in stub.prompts if m == "think"]
    assert any("<think>\nthe stub thinks\n</think>" in p for p in think_prompts)


def test_eval_phase_order_when_time_allows(tmp_path, stub):
    ctx = make_ctx(tmp_path)
    ctx.phases = [{"env": "styles", "seeds": [0, 1], "episode_timeout": 60, "need_min": 0},
                  {"env": "one-deal", "seeds": [0, 1], "episode_timeout": 60, "need_min": 20}]
    ctx.adapters = {n: tmp_path / n for n in ("think", "nodeal")}
    attach(ctx, stub)
    ctx.stage("eval", lambda: tk.stage_eval(ctx))
    assert [p["env"] for p in ctx.phase_log] == ["styles", "one-deal"] and all("end_min" in p for p in ctx.phase_log)
    assert (ctx.runs_dir / "one-deal" / "think").exists()


def test_eval_deadline_stops_cleanly(tmp_path, stub):
    ctx = make_ctx(tmp_path, budget=26.0)  # 1 min before the reserve: below the 5 min floor, nothing starts
    ctx.adapters = {n: tmp_path / n for n in ("think", "nodeal")}
    attach(ctx, stub)
    ctx.stage("eval", lambda: tk.stage_eval(ctx))
    assert stub.seen == [] and ctx.phase_log[0].get("skipped")


# ---------------------------------------------------------------- reports and finalize

def test_reports_and_finalize_pair_and_small_output(tmp_path, monkeypatch, stub):
    ctx = make_ctx(tmp_path)
    fake_training(monkeypatch)
    ctx.stage("train", lambda: tk.stage_train(ctx))
    fake_training(monkeypatch)
    tk.run_training(ctx, ctx.work / "smoke" / "train", {n: tk.train_extra(n, 0, 10240, smoke=True) for n in tk.ARMS})
    attach(ctx, stub)
    ctx.stage("eval", lambda: tk.stage_eval(ctx))
    ctx.stage("reports", lambda: tk.stage_reports(ctx))
    assert (ctx.runs_dir / "styles" / "think" / "report.txt").exists()
    tk.th(ctx)["data_stats"] = {"sets": {"think": {"n": 3}}}
    tk.th(ctx)["max_len_decision"] = {"max_len": 10240}
    tk.finalize(ctx)
    data = json.loads((ctx.work / "summary.json").read_text())
    assert data["pairs"] == [["think", "nodeal"]] and sorted(data["paired"]["styles"]) == ["think-nodeal"]
    assert data["sampling"]["think"]["keep_reasoning_turns"] == 99 and data["sampling"]["nodeal"] == te.SAMPLING
    assert data["max_len_decision"] == {"max_len": 10240} and data["data_stats"]["sets"]["think"]["n"] == 3
    assert data["think_run"]["training_meta"]["think"]["skipped"]["too_long"] == 3
    assert data["think_run"]["training_meta"]["think"]["keep_reasoning"] is True
    assert set(data["training"]) == {"think", "nodeal"} and data["serve_mode"] == "lora"
    for arm in ("think", "nodeal"):
        assert data["results"]["styles"][arm]["n_seeds"] == 4
    for n in ("think", "nodeal"):
        assert sorted(zipfile.ZipFile(ctx.work / f"adapter_{n}.zip").namelist()) == \
            ["adapter_config.json", "adapter_model.safetensors"]
    assert not list((ctx.work / "train").glob("*/epoch-*")) and not list((ctx.work / "smoke/train").glob("*/final"))
    assert (ctx.work / "train/think/final/adapter_model.safetensors").exists()
    assert (ctx.log_dir / "train_think_train_meta.json").exists() and (ctx.log_dir / "smoke_train_nodeal_train_log.txt").exists()


def test_halted_run_skips_stages_and_finalize_still_writes_summary(tmp_path):
    ctx = make_ctx(tmp_path)
    ctx.halt("smoke test failed: x")
    ran = []
    for name in ("train", "serve", "eval", "reports"):
        ctx.stage(name, lambda: ran.append(name))
    assert not ran
    tk.finalize(ctx)
    data = json.loads((ctx.work / "summary.json").read_text())
    assert data["halted"] and data["pairs"] == [["think", "nodeal"]] and (ctx.work / "halted.txt").exists()


# ---------------------------------------------------------------- data location (attached Kaggle dataset)

def test_locate_data_prefers_the_repo_folder(tmp_path):
    ctx = make_ctx(tmp_path)
    assert tk.locate_data(ctx, input_root=tmp_path / "no-such-input") == ctx.repo / tk.DATA_DIR_REL


def test_locate_data_finds_the_dataset_under_the_input_root_whatever_the_layout(tmp_path):
    for sub in ("one-deal-think-data", "datasets/shlydv/one-deal-think-data"):
        base = tmp_path / sub.replace("/", "_")
        ctx = make_ctx(base, data=False)
        inp = base / "input"
        write_data(inp / sub)
        (inp / "other" / "x").mkdir(parents=True)
        assert tk.locate_data(ctx, input_root=inp) == inp / sub and ctx.data_dir == inp / sub


def test_locate_data_needs_all_three_files(tmp_path):
    ctx = make_ctx(tmp_path, data=False)
    inp = tmp_path / "input"
    write_data(inp / "d")
    (inp / "d" / "nodeal.jsonl").unlink()
    assert tk.locate_data(ctx, input_root=inp) is None


def test_setup_halts_without_data_and_on_a_short_file(tmp_path, monkeypatch):
    monkeypatch.setattr(tk.te, "stage_setup", lambda ctx: None)
    monkeypatch.setattr(tk, "DATA_INPUT_ROOT", str(tmp_path / "no-such-input"))
    ctx = make_ctx(tmp_path / "a", data=False)
    ctx.stage("setup", lambda: tk.stage_setup(ctx))
    assert ctx.halted and "training data not found" in ctx.halted
    ctx = make_ctx(tmp_path / "b")
    d = ctx.repo / tk.DATA_DIR_REL
    lines = (d / "think.jsonl").read_text().splitlines()
    (d / "think.jsonl").write_text("\n".join(lines[:-1]) + "\n")
    ctx.stage("setup", lambda: tk.stage_setup(ctx))
    assert ctx.halted and "incomplete" in ctx.halted
    ctx = make_ctx(tmp_path / "c")
    ctx.stage("setup", lambda: tk.stage_setup(ctx))
    assert ctx.halted is None and tk.th(ctx)["data_stats"]["sets"]["think"]["n"] == 24
