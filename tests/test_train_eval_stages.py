"""The evaluation stages of kaggle/train_eval.py against a local stub completions server (no GPU,
no vLLM): file layout, sharding over two GPUs, request model names and thinking flag per arm in
both serve modes, the smoke stage's pass and halt paths, reports, and finalize."""

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "kaggle"), str(ROOT / "src")]

import train_eval as te  # noqa: E402
from one_deal_training import sft_text  # noqa: E402

CALL = '<tool_call>\n{"name": "get_status", "arguments": {}}\n</tool_call>'


class Stub:
    def __init__(self, text=CALL, fail=False):
        outer = self
        self.seen = []  # (model, prompt ends with empty think block)
        self.text, self.fail = text, fail

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.seen.append((body["model"], body["prompt"].endswith("<think>\n\n</think>\n\n")))
                if outer.fail:
                    self.send_response(400)
                    self.end_headers()
                    self.wfile.write(b"bad")
                    return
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


def make_ctx(tmp_path, n_gpus=2, seeds=(0, 1, 2, 3), budget=510):
    ctx = te.Ctx(work=tmp_path / "w", repo=ROOT, start=time.time(), budget_min=budget, commit="t", n_gpus=n_gpus,
                 vllm_ok=True, torch_ok=True, versions={"vllm": "0"},
                 phases=[{"env": "styles", "seeds": list(seeds), "episode_timeout": 60, "need_min": 0},
                         {"env": "shelf", "seeds": [0, 1], "episode_timeout": 60, "need_min": 10 ** 6}])
    ctx.render = sft_text.jinja_renderer(ctx.fixture)  # no tokenizer download; jinja_renderer's call shape differs:
    jr = ctx.render
    ctx.render = lambda conv, tools, enable_thinking=True: jr(conv, tools, enable_thinking=enable_thinking,
                                                              add_generation_prompt=True)
    ctx.adapters = {"filtered": tmp_path / "af", "control": tmp_path / "ac"}
    return ctx


def attach(ctx, stub):
    ctx.servers = {g: {"proc": None, "port": stub.port, "log": "", "served": []} for g in ctx.gpus}


def test_lora_mode_eval_reports_finalize(tmp_path):
    stub = Stub()
    try:
        ctx = make_ctx(tmp_path)
        attach(ctx, stub)
        ctx.stage("eval", lambda: te.stage_eval(ctx))
        assert not ctx.errors, ctx.errors
        for arm in ("base-think", "base-nothink", "filtered", "control"):
            shards = sorted((ctx.runs_dir / "styles" / arm).glob("shard*"))
            assert [s.name for s in shards] == ["shard0", "shard1"]
            seeds = [json.loads(l)["seed"] for s in shards for l in open(s / "episodes.jsonl")]
            assert sorted(seeds) == [0, 1, 2, 3]
            cfg = json.loads((shards[0] / "config.json").read_text())
            assert cfg["arm"] == arm and cfg["serve_mode"] == "lora" and cfg["env"] == "styles"
        assert not (ctx.runs_dir / "shelf").exists()  # skipped: not enough time
        assert ctx.phase_log[0]["env"] == "styles" and "skipped" in ctx.phase_log[1]
        models = {m for m, _ in stub.seen}
        assert models == {te.BASE, "filtered", "control"}
        nothink = {m for m, flag in stub.seen if flag}
        assert nothink == {te.BASE}  # only the base-nothink arm ends its prompt with the empty think block
        assert any(m == te.BASE and not flag for m, flag in stub.seen)
        ctx.stage("reports", lambda: te.stage_reports(ctx))
        assert (ctx.runs_dir / "styles" / "filtered" / "report.txt").exists()
        s = te.finalize(ctx)
        data = json.loads((ctx.work / "summary.json").read_text())
        assert data["serve_mode"] == "lora" and data["versions"] == {"vllm": "0"}
        for arm in ("base-think", "base-nothink", "filtered", "control"):
            r = data["results"]["styles"][arm]
            assert r["n_seeds"] == 4 and r["n_scored"] == 4 and r["errors"] == 0
            assert r["abandoned"] == 4 and r["mean"] == 0.0  # the stub only ever calls get_status: cap abandons
            assert "heldout" in r
        assert data["timings_min"]["total"] >= 0 and "eval" in data["timings_min"]
    finally:
        stub.close()


def test_arms_without_adapters_are_skipped(tmp_path):
    stub = Stub()
    try:
        ctx = make_ctx(tmp_path, n_gpus=1, seeds=(0, 1))
        ctx.adapters = {"filtered": tmp_path / "af"}  # control training failed
        attach(ctx, stub)
        te.stage_eval(ctx)
        assert sorted(p.name for p in (ctx.runs_dir / "styles").iterdir()) == ["base-nothink", "base-think", "filtered"]
        assert [p.name for p in (ctx.runs_dir / "styles" / "filtered").iterdir()] == ["shard0"]
    finally:
        stub.close()


def test_merged_mode_serves_models_in_turn(tmp_path, monkeypatch):
    stub = Stub()
    started = []
    try:
        ctx = make_ctx(tmp_path, seeds=(0, 1))
        ctx.mode = "merged"
        monkeypatch.setattr(te, "merge_adapters", lambda c, a: c.merged.update({n: tmp_path / n for n in a}) or True)

        def fake_start(c, gpu, model, served, extra=(), tag=""):
            started.append((gpu, model, tuple(extra), tuple(served)))
            c.servers[gpu] = {"proc": None, "port": stub.port, "log": "", "served": list(served)}
            return True
        monkeypatch.setattr(te, "start_server", fake_start)
        te.stage_eval(ctx)
        assert not ctx.errors, ctx.errors
        assert [m for g, m, _e, _s in started if g == 0] == [te.BASE, str(tmp_path / "filtered"), str(tmp_path / "control")]
        assert ("--served-model-name", "filtered") in [e for _g, _m, e, _s in started]
        for arm in ("base-think", "base-nothink", "filtered", "control"):
            assert (ctx.runs_dir / "styles" / arm / "shard1" / "episodes.jsonl").exists()
        assert ctx.servers == {}  # stopped after each model
    finally:
        stub.close()


def fake_training(ctx, monkeypatch, tmp_path):
    def run_training(c, out_root, extra, names=("filtered", "control")):
        done = {}
        for n in names:
            d = out_root / n
            (d / "final").mkdir(parents=True)
            (d / "final" / "adapter_config.json").write_text("{}")
            (d / "final" / "adapter_model.safetensors").write_text("x")
            (d / "train_log.txt").write_text("step 5/30 epoch 1 loss 1.5000 lr 1.0e-04 loss_tokens_seen 1 skipped_steps 0 elapsed_s 1\n"
                                             "step 30/30 epoch 4 loss 0.9000 lr 1.0e-06 loss_tokens_seen 9 skipped_steps 0 elapsed_s 9\n")
            (d / "train_meta.json").write_text(json.dumps({"steps_done": 30, "total_steps": 30, "skipped_steps": 0,
                                                           "peak_gpu_mem_gb": 5.0, "minutes": 1.0, "n_games": 16}))
            done[n] = d / "final"
        return done
    monkeypatch.setattr(te, "run_training", run_training)


def test_smoke_passes(tmp_path, monkeypatch):
    stub = Stub()
    try:
        ctx = make_ctx(tmp_path)
        fake_training(ctx, monkeypatch, tmp_path)
        monkeypatch.setattr(te, "serve_lora", lambda c, gpus, ad, tag="": attach(c, stub) or True)
        monkeypatch.setattr(te, "adapters_change_output", lambda c, ad: {n: True for n in ad})
        ctx.stage("smoke", lambda: te.stage_smoke(ctx))
        assert ctx.halted is None, ctx.halted
        assert ctx.smoke["passed"] is True and ctx.smoke["serve_mode"] == "lora"
        assert (ctx.work / "smoke_result.json").exists()
        assert ctx.adapters == {"filtered": tmp_path / "af", "control": tmp_path / "ac"}  # restored
        assert (ctx.work / "smoke/runs/styles/filtered/shard0/episodes.jsonl").exists()
        assert not (ctx.work / "smoke/runs/styles/filtered/shard1").exists()  # smoke uses one GPU
    finally:
        stub.close()


def test_smoke_failure_halts_later_stages_and_finalize_still_runs(tmp_path, monkeypatch):
    stub = Stub(fail=True)
    try:
        ctx = make_ctx(tmp_path)
        fake_training(ctx, monkeypatch, tmp_path)
        monkeypatch.setattr(te, "serve_lora", lambda c, gpus, ad, tag="": attach(c, stub) or True)
        monkeypatch.setattr(te, "adapters_change_output", lambda c, ad: {n: True for n in ad})
        ctx.stage("smoke", lambda: te.stage_smoke(ctx))
        assert ctx.halted and "smoke test failed" in ctx.halted
        assert (ctx.work / "smoke_failure.txt").read_text().strip()
        ran = []
        ctx.stage("train", lambda: ran.append(1))
        assert not ran
        te.finalize(ctx)
        data = json.loads((ctx.work / "summary.json").read_text())
        assert data["halted"] and data["smoke"]["passed"] is False
    finally:
        stub.close()


def test_smoke_unapplied_adapters_fail(tmp_path, monkeypatch):
    stub = Stub()
    try:
        ctx = make_ctx(tmp_path)
        fake_training(ctx, monkeypatch, tmp_path)
        monkeypatch.setattr(te, "serve_lora", lambda c, gpus, ad, tag="": attach(c, stub) or True)
        monkeypatch.setattr(te, "adapters_change_output", lambda c, ad: {n: False for n in ad})
        ctx.stage("smoke", lambda: te.stage_smoke(ctx))
        assert ctx.halted and "not applied" in ctx.halted
    finally:
        stub.close()


def test_stage_skips_when_budget_short(tmp_path):
    ctx = make_ctx(tmp_path, budget=1)
    ran = []
    assert ctx.stage("x", lambda: ran.append(1), need_min=30) is None and not ran
    assert ctx.stage("boom", lambda: 1 / 0) is None and "boom" in ctx.errors[0]


def test_train_stage_drops_smoke_merged_weights_and_sets_adapters(tmp_path, monkeypatch):
    ctx = make_ctx(tmp_path)
    ctx.merged = {"filtered": tmp_path / "old"}
    seen = {}

    def fake_run_training(c, out_root, extra, names=("filtered", "control")):
        seen["extra"] = extra
        seen["out"] = out_root
        return {n: out_root / n / "final" for n in names}
    monkeypatch.setattr(te, "run_training", fake_run_training)
    te.stage_train(ctx)
    assert ctx.merged == {} and set(ctx.adapters) == {"filtered", "control"}
    assert seen["out"] == ctx.work / "train" and seen["extra"][0] == "--time-limit-min"
    assert float(seen["extra"][1]) == te.TRAIN_MAX_MIN  # plenty of budget: the default limit applies
    short = make_ctx(tmp_path, budget=100)
    with pytest.raises(RuntimeError):
        te.stage_train(short)
