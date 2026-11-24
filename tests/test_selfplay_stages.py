"""The run-2 stages of kaggle/selfplay.py against a local stub completions server (no GPU, no vLLM, no
network): locating s0, generation layout / model name / temperature, evaluation arms, smoke pass and failure,
data halt, training stage, reports and finalize."""

import json
import sys
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "kaggle"), str(ROOT / "src")]

import selfplay as sp  # noqa: E402
import train_eval as te  # noqa: E402
from one_deal_training import sft_text  # noqa: E402

CALL = '<tool_call>\n{"name": "get_status", "arguments": {}}\n</tool_call>'


class Stub:
    def __init__(self, text=CALL, fail=False):
        outer = self
        self.seen = []  # (model, temperature)
        self.text, self.fail = text, fail

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.seen.append((body["model"], body.get("temperature")))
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


@pytest.fixture
def stub():
    s = Stub()
    yield s
    s.close()


def make_ctx(tmp_path, n_gpus=2, seeds=(0, 1, 2, 3), budget=450, with_s0=True):
    ctx = sp.make_ctx(work=tmp_path / "w", repo=ROOT, start=time.time(), budget_min=budget, commit="t", n_gpus=n_gpus,
                      vllm_ok=True, torch_ok=True, versions={"vllm": "0"},
                      phases=[{"env": "styles", "seeds": list(seeds), "episode_timeout": 60, "need_min": 0},
                              {"env": "one-deal", "seeds": [0, 1], "episode_timeout": 60, "need_min": 10 ** 6}])
    jr = sft_text.jinja_renderer(ctx.fixture)
    ctx.render = lambda conv, tools, enable_thinking=True: jr(conv, tools, enable_thinking=enable_thinking,
                                                              add_generation_prompt=True)
    if with_s0:
        s0 = ctx.work / "s0" / "final"
        s0.mkdir(parents=True)
        (s0 / "adapter_config.json").write_text("{}")
        (s0 / "adapter_model.safetensors").write_text("x")
        ctx.adapters = {"s0": s0}
    return ctx


def attach(ctx, stub):
    ctx.servers = {g: {"proc": None, "port": stub.port, "log": "", "served": []} for g in ctx.gpus}


def fake_serve(monkeypatch, stub):
    monkeypatch.setattr(te, "serve_lora", lambda c, gpus, ad, tag="": attach(c, stub) or True)


def make_adapter_dir(d: Path, big=True):
    d.mkdir(parents=True)
    (d / "adapter_config.json").write_text("{" + " " * 1169 + "}")
    (d / "adapter_model.safetensors").write_bytes(b"\0" * (1_100_000 if big else 10))
    return d


def record(seed, score, style="schedule", no_deal=False):
    msgs = [{"role": "system", "content": "brief"}, {"role": "user", "content": "kickoff"},
            {"role": "assistant", "content": "", "tool_calls": [{"type": "function", "id": f"c{seed}",
                                                                  "function": {"name": "get_forecast", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": f"c{seed}", "content": "{}"}]
    return {"seed": seed, "status": "done", "score": score, "outcome": "deal", "abandoned": False, "tool_errors": 0,
            "text_only_turns": 0, "env": "styles", "tool_calls_total": 1,
            "scenario": {"public": {}, "hidden": {"style": style, "no_deal": no_deal}}, "messages": msgs}


def write_gen(root: Path, n_reps: int, n_seeds: int):
    for k in range(n_reps):
        d = root / "styles" / f"rep{k}"
        d.mkdir(parents=True)
        with open(d / "episodes.jsonl", "w") as f:
            for s in range(n_seeds):
                f.write(json.dumps(record(s + 1, round(((s * 3 + k) % 10) / 10, 2))) + "\n")


# ---------------------------------------------------------------- locate s0

def test_locate_s0_found_copies_and_records(tmp_path, monkeypatch):
    src = make_adapter_dir(tmp_path / "in" / "train" / "control" / "final")
    monkeypatch.setattr(sp, "S0_INPUT_DIRS", [str(tmp_path / "nope"), str(src)])
    monkeypatch.setattr(sp, "S0_SEARCH_ROOT", str(tmp_path / "no-input"))
    ctx = make_ctx(tmp_path, with_s0=False)
    ctx.stage("locate", lambda: sp.stage_locate_s0(ctx))
    assert ctx.halted is None and not ctx.errors
    dst = ctx.work / "s0" / "final"
    assert ctx.adapters == {"s0": dst} and te.adapter_ok(dst)
    info = sp.sp(ctx)["s0"]
    assert info["source"] == str(src) and info["sizes"]["adapter_model.safetensors"] == 1_100_000


def test_locate_s0_recursive_search_skips_smoke(tmp_path, monkeypatch):
    make_adapter_dir(tmp_path / "input" / "x" / "smoke" / "train" / "control" / "final")
    good = make_adapter_dir(tmp_path / "input" / "y" / "z" / "train" / "control" / "final")
    monkeypatch.setattr(sp, "S0_INPUT_DIRS", [])
    monkeypatch.setattr(sp, "S0_SEARCH_ROOT", str(tmp_path / "input"))
    found, searched = sp.find_s0()
    assert found == good and len(searched) == 1


def test_locate_s0_too_small_halts(tmp_path, monkeypatch):
    src = make_adapter_dir(tmp_path / "in" / "final", big=False)
    monkeypatch.setattr(sp, "S0_INPUT_DIRS", [str(src)])
    ctx = make_ctx(tmp_path, with_s0=False)
    ctx.stage("locate", lambda: sp.stage_locate_s0(ctx))
    assert ctx.halted and "looks empty" in ctx.halted


def test_locate_s0_missing_halts_and_finalize_still_writes_summary(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sp, "S0_INPUT_DIRS", [str(tmp_path / "nope")])
    monkeypatch.setattr(sp, "S0_SEARCH_ROOT", str(tmp_path / "also-nope"))
    ctx = make_ctx(tmp_path, with_s0=False)
    ctx.stage("locate", lambda: sp.stage_locate_s0(ctx))
    assert ctx.halted and "s0 adapter not found" in ctx.halted and str(tmp_path / "nope") in ctx.halted
    ran = []
    for name in ("smoke", "generate", "train"):
        ctx.stage(name, lambda: ran.append(name))
    assert not ran
    sp.finalize(ctx)
    data = json.loads((ctx.work / "summary.json").read_text())
    assert data["halted"] and data["s0"] is None and data["pairs"] == [["best", "random"], ["best", "s0"], ["random", "s0"]]


# ---------------------------------------------------------------- generation and evaluation

def test_generate_layout_model_and_temperature_then_eval_arms(tmp_path, monkeypatch, stub):
    monkeypatch.setattr(sp, "GEN_N_SEEDS", 6)
    ctx = make_ctx(tmp_path)
    fake_serve(monkeypatch, stub)
    ctx.stage("generate", lambda: sp.stage_generate(ctx))
    assert not ctx.errors, ctx.errors
    seeds_all = []
    for k in range(sp.K_REPS):
        shards = sorted((ctx.work / "gen" / "styles" / f"rep{k}").glob("shard*"))
        assert [s.name for s in shards] == ["shard0", "shard1"]
        seeds = [json.loads(l)["seed"] for s in shards for l in open(s / "episodes.jsonl")]
        assert len(seeds) == len(set(seeds)) == 6 and min(seeds) >= sp.GEN_FIRST_SEED
        seeds_all.append(sorted(seeds))
        assert (ctx.work / "gen" / "styles" / f"rep{k}" / "episodes.jsonl").exists()  # merged
        cfg = json.loads((shards[0] / "config.json").read_text())
        assert cfg["arm"] == f"rep{k}" and cfg["request_model"] == "s0" and cfg["sampling"]["temperature"] == 0.8
        assert cfg["sampling"]["top_p"] == te.SAMPLING["top_p"] and cfg["enable_thinking"] is True
    assert all(s == seeds_all[0] for s in seeds_all)  # every rep plays the same seeds
    assert {m for m, _t in stub.seen} == {"s0"} and {t for _m, t in stub.seen} == {0.8}
    gen = sp.sp(ctx)["generation"]
    assert set(gen["reps"]) == {f"rep{k}" for k in range(sp.K_REPS)} and gen["reps"]["rep0"]["games_written"] == 6
    assert ctx.servers == {}
    # evaluation: three arms, te.SAMPLING temperature
    stub.seen.clear()
    ctx.adapters = {n: tmp_path / n for n in ("s0", "best", "random")}
    attach(ctx, stub)
    ctx.stage("eval", lambda: te.stage_eval(ctx))
    assert not ctx.errors, ctx.errors
    assert {m for m, _t in stub.seen} == {"s0", "best", "random"}
    assert {t for _m, t in stub.seen} == {0.6}
    assert sorted(p.name for p in (ctx.runs_dir / "styles").iterdir()) == ["best", "random", "s0"]
    assert not (ctx.runs_dir / "one-deal").exists()


def test_generate_refuses_when_time_is_short(tmp_path):
    ctx = make_ctx(tmp_path, budget=200)  # 200 - 25 - 100 - 80 = -5 min
    with pytest.raises(RuntimeError, match="generation"):
        sp.stage_generate(ctx)


# ---------------------------------------------------------------- build data, train

def test_build_data_halts_when_too_few_games(tmp_path):
    ctx = make_ctx(tmp_path)
    write_gen(ctx.work / "gen", 4, 12)
    ctx.stage("build", lambda: sp.stage_build_data(ctx))
    assert ctx.halted and "too few training games" in ctx.halted
    assert (ctx.work / "data" / "best.jsonl").exists()
    ran = []
    ctx.stage("train", lambda: ran.append(1))
    assert not ran


def test_build_data_ok_points_training_at_the_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "MIN_TRAIN_GAMES", 5)
    ctx = make_ctx(tmp_path)
    write_gen(ctx.work / "gen", 4, 12)
    ctx.stage("build", lambda: sp.stage_build_data(ctx))
    assert ctx.halted is None and ctx.data_dir == ctx.work / "data"
    st = sp.sp(ctx)["data_stats"]
    assert st["n_games"]["best"] == st["n_games"]["random"] > 0


def fake_training(monkeypatch, seen=None):
    def run_training(c, out_root, extra, names=("filtered", "control")):
        if seen is not None:
            seen.update(extra=list(extra), names=tuple(names), out=out_root, data=Path(c.data_dir),
                        data_exists={n: (Path(c.data_dir) / f"{n}.jsonl").exists() for n in names})
        done = {}
        for n in names:
            d = out_root / n
            (d / "final").mkdir(parents=True)
            (d / "final" / "adapter_config.json").write_text("{}")
            (d / "final" / "adapter_model.safetensors").write_text("x")
            (d / "epoch-1").mkdir()
            (d / "epoch-1" / "adapter_model.safetensors").write_text("x")
            (d / "train_log.txt").write_text("step 5/30 epoch 1 loss 1.5000 lr 1.0e-04 loss_tokens_seen 1 skipped_steps 0 elapsed_s 1\n"
                                             "step 30/30 epoch 4 loss 0.9000 lr 1.0e-06 loss_tokens_seen 9 skipped_steps 0 elapsed_s 9\n")
            (d / "train_meta.json").write_text(json.dumps({"steps_done": 30, "total_steps": 30, "skipped_steps": 0,
                                                           "peak_gpu_mem_gb": 5.0, "minutes": 1.0, "n_games": 16}))
            done[n] = d / "final"
        return done
    monkeypatch.setattr(te, "run_training", run_training)


def test_train_stage_trains_best_and_random_and_keeps_s0(tmp_path, monkeypatch):
    seen = {}
    fake_training(monkeypatch, seen)
    ctx = make_ctx(tmp_path)
    write_gen(ctx.work / "data", 0, 0)
    ctx.merged = {"s0": tmp_path / "m0", "best": tmp_path / "old"}
    sp.stage_train(ctx)
    assert seen["names"] == ("best", "random") and seen["out"] == ctx.work / "train"
    assert seen["extra"][0] == "--time-limit-min" and float(seen["extra"][1]) == sp.TRAIN_MAX_MIN
    assert seen["data"] == ctx.work / "data"
    assert set(ctx.adapters) == {"s0", "best", "random"} and ctx.merged == {"s0": tmp_path / "m0"}
    with pytest.raises(RuntimeError):
        sp.stage_train(make_ctx(tmp_path / "short", budget=100))


# ---------------------------------------------------------------- smoke

def fake_play_reps(monkeypatch):
    """Generation stand-in that writes usable games (the stub model only ever calls get_status, which abandons)."""
    calls = []

    def play(ctx, reps, seeds, gpus, out_root, *, deadline_min, label, episode_timeout=sp.GEN_EPISODE_TIMEOUT):
        calls.append((list(reps), list(seeds), list(gpus)))
        for r in reps:
            d = out_root / "styles" / r
            d.mkdir(parents=True)
            with open(d / "episodes.jsonl", "w") as f:
                for i, s in enumerate(seeds):
                    f.write(json.dumps(record(s, 0.1 * (i + 1 + (r == "rep1")))) + "\n")
    monkeypatch.setattr(sp, "play_reps", play)
    return calls


def test_smoke_passes(tmp_path, monkeypatch, stub):
    ctx = make_ctx(tmp_path)
    saved = dict(ctx.adapters)
    saved_data = ctx.data_dir
    seen = {}
    fake_training(monkeypatch, seen)
    calls = fake_play_reps(monkeypatch)
    fake_serve(monkeypatch, stub)
    monkeypatch.setattr(te, "adapters_change_output", lambda c, ad: {n: True for n in ad})
    ctx.stage("smoke", lambda: sp.stage_smoke(ctx))
    assert ctx.halted is None, ctx.halted
    assert ctx.smoke["passed"] is True and ctx.smoke["serve_mode"] == "lora"
    assert (ctx.work / "smoke_result.json").exists() and not (ctx.work / "smoke_failure.txt").exists()
    assert calls[0][0] == ["rep0", "rep1"] and len(calls[0][1]) == 4 and calls[0][2] == [0]
    assert seen["names"] == ("best", "random") and seen["data"] == ctx.work / "smoke" / "data"
    assert all(seen["data_exists"].values())
    assert seen["extra"] == ["--max-steps", "30", "--limit-games", "16", "--grad-accum", "2", "--epochs", "5",
                             "--log-every", "5", "--time-limit-min", "25"]
    assert ctx.adapters == saved and ctx.data_dir == saved_data  # restored
    for arm in ("s0", "best", "random"):
        assert (ctx.work / "smoke/runs/styles" / arm / "shard0/episodes.jsonl").exists()
        assert ctx.smoke[arm]["tool_calls"] > 0
    assert not (ctx.work / "smoke/runs/styles/s0/shard1").exists()  # one GPU


def test_smoke_failure_halts_and_finalize_still_runs(tmp_path, monkeypatch, stub):
    """Real generation against the stub: the stub model abandons every game, so the smoke data set is empty."""
    ctx = make_ctx(tmp_path)
    fake_training(monkeypatch)
    fake_serve(monkeypatch, stub)
    monkeypatch.setattr(te, "adapters_change_output", lambda c, ad: {n: True for n in ad})
    ctx.stage("smoke", lambda: sp.stage_smoke(ctx))
    assert ctx.halted and "smoke test failed" in ctx.halted and "smoke data has" in ctx.halted
    assert (ctx.work / "smoke_failure.txt").read_text().strip()
    assert {m for m, _t in stub.seen} == {"s0"} and {t for _m, t in stub.seen} == {0.8}
    ran = []
    ctx.stage("generate", lambda: ran.append(1))
    assert not ran
    sp.finalize(ctx)
    data = json.loads((ctx.work / "summary.json").read_text())
    assert data["halted"] and data["smoke"]["passed"] is False


def test_smoke_unapplied_s0_fails(tmp_path, monkeypatch, stub):
    ctx = make_ctx(tmp_path)
    fake_serve(monkeypatch, stub)
    monkeypatch.setattr(te, "adapters_change_output", lambda c, ad: {n: False for n in ad})
    ctx.stage("smoke", lambda: sp.stage_smoke(ctx))
    assert ctx.halted and "not applied" in ctx.halted


def test_smoke_without_s0_fails(tmp_path):
    ctx = make_ctx(tmp_path, with_s0=False)
    ctx.stage("smoke", lambda: sp.stage_smoke(ctx))
    assert ctx.halted and "s0 adapter is not in place" in ctx.halted


# ---------------------------------------------------------------- reports and finalize

def test_reports_and_finalize_three_pairs_and_small_output(tmp_path, monkeypatch, stub):
    ctx = make_ctx(tmp_path)
    fake_training(monkeypatch)
    ctx.stage("train", lambda: te.run_training(ctx, ctx.work / "train", [], names=("best", "random")))
    fake_training(monkeypatch)
    te.run_training(ctx, ctx.work / "smoke" / "train", [], names=("best", "random"))
    ctx.adapters = {"s0": tmp_path / "s0", "best": ctx.work / "train/best/final", "random": ctx.work / "train/random/final"}
    attach(ctx, stub)
    ctx.stage("eval", lambda: sp.stage_eval(ctx))
    ctx.stage("reports", lambda: sp.stage_reports(ctx))
    assert (ctx.runs_dir / "styles" / "best" / "report.txt").exists()
    sp.sp(ctx)["s0"] = {"source": "/kaggle/input/x"}
    sp.sp(ctx)["generation"] = {"temperature": 0.8}
    sp.sp(ctx)["data_stats"] = {"n_games": {"best": 3, "random": 3}}
    sp.finalize(ctx)
    data = json.loads((ctx.work / "summary.json").read_text())
    assert sorted(data["paired"]["styles"]) == ["best-random", "best-s0", "random-s0"]
    assert data["pairs"] == [["best", "random"], ["best", "s0"], ["random", "s0"]]
    assert data["s0"]["source"] == "/kaggle/input/x" and data["generation"]["temperature"] == 0.8
    assert data["data_stats"]["n_games"]["best"] == 3 and data["serve_mode"] == "lora"
    assert set(data["training"]) == {"best", "random"} and data["versions"] == {"vllm": "0"}
    for arm in ("s0", "best", "random"):
        r = data["results"]["styles"][arm]
        assert r["n_seeds"] == 4 and r["errors"] == 0 and "heldout" in r
    assert not (ctx.work / "adapter_filtered.zip").exists()
    for n in ("best", "random"):
        names = zipfile.ZipFile(ctx.work / f"adapter_{n}.zip").namelist()
        assert sorted(names) == ["adapter_config.json", "adapter_model.safetensors"]
    # output kept small: checkpoints and smoke weights gone, logs and metas kept
    assert not list((ctx.work / "train").glob("*/epoch-*")) and not list((ctx.work / "smoke/train").glob("*/final"))
    assert not list((ctx.work / "smoke/train").glob("*/epoch-*"))
    assert (ctx.work / "train/best/final/adapter_model.safetensors").exists()
    assert (ctx.work / "smoke/train/best/train_meta.json").exists()
    assert (ctx.log_dir / "train_best_train_log.txt").exists() and (ctx.log_dir / "smoke_train_random_train_meta.json").exists()
    assert not (ctx.work / "s0").exists()
