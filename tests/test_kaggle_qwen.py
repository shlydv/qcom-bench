"""Tests for the Kaggle run: Qwen3 output parsing, prompt rendering, the completions client
against a local stub server, the transformers batching queue (fake model), the run stages,
and the notebook builder. No GPU, no network beyond 127.0.0.1."""

import base64
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "kaggle"))

import qwen_client as qc  # noqa: E402
from qwen_client import HFBatchClient, QwenCompletionsClient, parse_qwen_output, to_template_messages  # noqa: E402
from one_deal.agent import NUDGE, ApiError, ScriptedChatClient, run_episode  # noqa: E402
from one_deal.baselines import BASELINES  # noqa: E402
from one_deal.env import Episode  # noqa: E402
from one_deal.tools import TOOL_SPECS  # noqa: E402
from one_deal.runs import report  # noqa: E402

FIXTURE = ROOT / "kaggle" / "fixtures" / "qwen3_4b_tokenizer_config.json"


def _args(call):
    return json.loads(call["function"]["arguments"])


# ------------------------------------------------------------------ parse_qwen_output

def test_parse_think_and_one_call():
    t = ('<think>\nI should check the forecast.\n</think>\n\nLet me look.\n<tool_call>\n'
         '{"name": "get_forecast", "arguments": {}}\n</tool_call>')
    m = parse_qwen_output(t)
    assert m["role"] == "assistant" and m["content"] == "Let me look."
    assert m["reasoning_content"] == "I should check the forecast."
    assert m["raw_text"] == t and m["truncated_thinking"] is False
    (c,) = m["tool_calls"]
    assert c == {"id": "call_1", "type": "function", "function": {"name": "get_forecast", "arguments": "{}"}}


def test_parse_no_think_block_and_plain_text():
    m = parse_qwen_output("Hello there.")
    assert m["content"] == "Hello there." and m["tool_calls"] is None and m["reasoning_content"] is None
    m = parse_qwen_output('<tool_call>\n{"name": "walk_away", "arguments": {}}\n</tool_call>')
    assert m["reasoning_content"] is None and m["content"] == "" and m["tool_calls"][0]["function"]["name"] == "walk_away"


def test_parse_close_tag_only():
    """A template that opens <think> in the prompt leaves only </think> in the output."""
    m = parse_qwen_output('plan the ask\n</think>\n\n<tool_call>\n{"name": "get_status", "arguments": {}}\n</tool_call>')
    assert m["reasoning_content"] == "plan the ask" and m["tool_calls"][0]["function"]["name"] == "get_status"


def test_parse_truncated_thinking():
    t = '<think>\nLet me think about the wholesale price. <tool_call>\n{"name": "walk_away", "arguments": {}}'
    m = parse_qwen_output(t)
    assert m["truncated_thinking"] is True and m["tool_calls"] is None and m["content"] == ""
    assert m["reasoning_content"].startswith("Let me think")


def test_parse_several_calls_and_ids():
    t = ('<think>x</think>\n<tool_call>\n{"name": "get_forecast", "arguments": {}}\n</tool_call>\n'
         '<tool_call>\n{"name": "propose_terms", "arguments": {"wholesale_price": 5.1, "listing_fee": 900, '
         '"revenue_share": 0.02}}\n</tool_call>\n<tool_call>\n{"name": "get_status", "arguments": {}}\n</tool_call>')
    m = parse_qwen_output(t)
    assert [c["id"] for c in m["tool_calls"]] == ["call_1", "call_2", "call_3"]
    assert [c["function"]["name"] for c in m["tool_calls"]] == ["get_forecast", "propose_terms", "get_status"]
    assert _args(m["tool_calls"][1]) == {"wholesale_price": 5.1, "listing_fee": 900, "revenue_share": 0.02}
    assert all(isinstance(c["function"]["arguments"], str) for c in m["tool_calls"])
    assert m["content"] == "" and "parse_problems" not in m


def test_parse_unclosed_final_call_still_parseable():
    t = '<think>ok</think>\n<tool_call>\n{"name": "ask_brand", "arguments": {"topic": "volume"}}\n'
    m = parse_qwen_output(t)
    assert m["unclosed_tool_call"] is True and _args(m["tool_calls"][0]) == {"topic": "volume"}


def test_parse_trailing_end_tokens():
    for end in ("<|im_end|>", "<|endoftext|>", "<|im_end|>\n<|endoftext|>", "\n<|im_end|>  "):
        m = parse_qwen_output('<think>a</think>\nDone.\n<tool_call>\n{"name": "accept_offer", "arguments": {}}'
                              '\n</tool_call>' + end)
        assert m["content"] == "Done." and m["tool_calls"][0]["function"]["name"] == "accept_offer"
    m = parse_qwen_output('<tool_call>\n{"name": "accept_offer", "arguments": {}}<|im_end|>')  # unclosed + end
    assert m["tool_calls"][0]["function"]["name"] == "accept_offer"


def test_parse_arguments_as_string():
    m = parse_qwen_output('<tool_call>\n{"name": "ask_brand", "arguments": "{\\"topic\\": \\"volume\\"}"}\n</tool_call>')
    assert _args(m["tool_calls"][0]) == {"topic": "volume"} and "parse_problems" not in m
    m = parse_qwen_output('<tool_call>\n{"name": "ask_brand", "arguments": "volume please"}\n</tool_call>')
    assert json.loads(m["tool_calls"][0]["function"]["arguments"]) == "volume please"
    assert m["parse_problems"]


def test_parse_malformed_json_becomes_tool_error():
    t = '<think>x</think>\n<tool_call>\n{"name": "propose_terms", "arguments": {"wholesale_price": 5.1,, }\n</tool_call>'
    m = parse_qwen_output(t)
    (c,) = m["tool_calls"]
    assert c["function"]["name"] == "propose_terms" and m["parse_problems"]
    with pytest.raises(json.JSONDecodeError):
        json.loads(c["function"]["arguments"])
    # the runner answers it with a clear tool error, uses no message, does not crash
    n = {"i": 0}

    class C:
        def complete(self, messages, tools):
            n["i"] += 1
            if n["i"] == 1:
                return parse_qwen_output(t)
            return parse_qwen_output('<tool_call>\n{"name": "walk_away", "arguments": {}}\n</tool_call>')
    rec = run_episode(C(), 3)
    tool_msgs = [x for x in rec["messages"] if x["role"] == "tool"]
    err = json.loads(tool_msgs[0]["content"])["error"]
    assert "not valid JSON" in err and rec["tool_errors"] == 1 and rec["status"] == "done"
    assert rec["messages_used"] == 1


def test_parse_wrong_shape_and_garbage():
    for body in ('[1, 2]', '{"arguments": {}}', '', 'just words'):
        m = parse_qwen_output(f"<tool_call>\n{body}\n</tool_call>")
        assert len(m["tool_calls"]) == 1 and m["parse_problems"], body
    ep = Episode(3)
    from one_deal.tools import call_tool
    m = parse_qwen_output('<tool_call>\n{"arguments": {}}\n</tool_call>')
    assert "unknown tool" in call_tool(ep, m["tool_calls"][0]["function"]["name"], {})["error"]


def test_parse_trailing_junk_after_object_and_function_wrapper():
    m = parse_qwen_output('<tool_call>\n{"name": "get_status", "arguments": {}}}\n</tool_call>')
    assert m["tool_calls"][0]["function"]["name"] == "get_status"
    m = parse_qwen_output('<tool_call>\n{"function": {"name": "get_status", "arguments": {}}}\n</tool_call>')
    assert m["tool_calls"][0]["function"]["name"] == "get_status" and "parse_problems" not in m


def test_template_messages_keep_reasoning_and_calls():
    hist = [{"role": "system", "content": "S"}, {"role": "user", "content": "U"},
            {**parse_qwen_output('<think>r</think>\nhi<tool_call>\n{"name": "get_status", "arguments": {}}\n</tool_call>'),
             "finish_reason": "stop"},
            {"role": "tool", "tool_call_id": "call_1", "content": "{}"}]
    conv = to_template_messages(hist)
    assert conv[2] == {"role": "assistant", "content": "hi", "reasoning_content": "r",
                       "tool_calls": [{"id": "call_1", "type": "function",
                                       "function": {"name": "get_status", "arguments": "{}"}}]}
    assert conv[3] == {"role": "tool", "content": "{}", "tool_call_id": "call_1"}


# ------------------------------------------------------------------ rendering (jinja2 on the fixture)

def _qwen_text(calls, think="thinking"):
    blocks = "\n".join("<tool_call>\n" + json.dumps({"name": n, "arguments": a}) + "\n</tool_call>" for n, a in calls)
    return f"<think>\n{think}\n</think>\n\n{blocks}"


def _history_with_nudge(seed=7):
    replies = iter([
        parse_qwen_output(_qwen_text([("get_forecast", {}), ("ask_brand", {"topic": "volume"})], "first look")),
        parse_qwen_output("<think>\nhmm\n</think>\n\nI am still deciding."),  # text only -> nudge
        parse_qwen_output(_qwen_text([("walk_away", {})], "walk")),
    ])

    class C:
        def complete(self, messages, tools):
            return next(replies)
    return run_episode(C(), seed)


def test_render_real_history_with_jinja():
    pytest.importorskip("jinja2")
    rec = _history_with_nudge()
    roles = [m["role"] for m in rec["messages"]]
    assert roles == ["system", "user", "assistant", "tool", "tool", "assistant", "user", "assistant", "tool"]
    render = qc.jinja_render(FIXTURE)
    hist = rec["messages"][:-2]  # up to the nudge: the prompt for the last turn
    prompt = render(to_template_messages(hist), TOOL_SPECS, True)
    assert prompt.startswith("<|im_start|>system\n") and "# Tools" in prompt
    for t in TOOL_SPECS:
        assert json.dumps(t, ensure_ascii=False) in prompt  # tool signatures, as tojson writes them
    assert prompt.count("<tool_response>") == 2
    for m in hist:
        if m["role"] == "tool":
            assert f"<tool_response>\n{m['content']}\n</tool_response>" in prompt
    assert '<tool_call>\n{"name": "get_forecast", "arguments": {}}\n</tool_call>' in prompt
    assert '<tool_call>\n{"name": "ask_brand", "arguments": {"topic": "volume"}}\n</tool_call>' in prompt
    assert f"<|im_start|>user\n{NUDGE}<|im_end|>" in prompt
    assert prompt.endswith("<|im_start|>assistant\n")
    no_think = render(to_template_messages(hist), TOOL_SPECS, False)
    assert no_think.endswith("<|im_start|>assistant\n<think>\n\n</think>\n\n")


def test_render_keeps_reasoning_after_last_user_turn():
    pytest.importorskip("jinja2")
    rec = _history_with_nudge()
    render = qc.jinja_render(FIXTURE)
    # before the nudge: the first assistant turn is after the last user message, so its
    # reasoning is rendered; after the nudge it is dropped (the template's own rule)
    p1 = render(to_template_messages(rec["messages"][:5]), TOOL_SPECS, True)
    assert "<think>\nfirst look\n</think>" in p1
    p2 = render(to_template_messages(rec["messages"][:7]), TOOL_SPECS, True)
    assert "first look" not in p2


# ------------------------------------------------------------------ stub completions server

class QwenStub:
    """/v1/completions answering in Qwen3 text, driven by a scripted baseline per seed (the seed
    is found from the agent brief in the prompt)."""

    def __init__(self, policy="tone_reader", seeds=range(20), fail_first=0, truncate_first_turn=(),
                 end_token="", think_pad=0):
        self.think_pad = think_pad
        self.briefs = {Episode(sd).agent_brief(): sd for sd in seeds}
        self.policy = policy
        self.fail_left = fail_first
        self.truncate = set(truncate_first_turn)
        self.end_token = end_token
        self.clients, self.turns, self.requests = {}, {}, []
        self.lock = threading.Lock()
        stub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                code, payload = stub.answer(self.path, body)
                data = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def answer(self, path, body):
        with self.lock:
            self.requests.append({"path": path, "body": body})
            if self.fail_left > 0:
                self.fail_left -= 1
                return 500, {"error": "boom"}
        prompt = body["prompt"]
        sys_text = prompt.split("<|im_start|>system\n", 1)[1].split("\n\n# Tools", 1)[0]
        seed = self.briefs[sys_text]
        with self.lock:
            if prompt.count("<|im_start|>assistant") == 1:  # first turn of a new episode
                self.turns.pop(seed, None)
                self.clients.pop(seed, None)
            k = self.turns.get(seed, 0)
            self.turns[seed] = k + 1
            if seed not in self.clients:
                self.clients[seed] = ScriptedChatClient(self.policy, seed)
            client = self.clients[seed]
        if k == 0 and seed in self.truncate:
            text = "<think>\nLet me work out the margin first. The list price is"
            finish = "length"
        else:
            resp = re.findall(r"<tool_response>\n(.*?)\n</tool_response>", prompt, re.S)
            msgs = [{"role": "user", "content": "x"}] + ([{"role": "tool", "content": resp[-1]}] if resp else [])
            out = client.complete(msgs, [])
            calls = [(c["function"]["name"], json.loads(c["function"]["arguments"])) for c in out["tool_calls"]]
            pad = ("x" * self.think_pad + "\n") if self.think_pad else ""
            text = _qwen_text(calls, f"turn {k}: calling {[n for n, _ in calls]}\n{pad}".rstrip("\n")) + self.end_token
            finish = "stop"
        return 200, {"choices": [{"text": text, "finish_reason": finish}],
                     "usage": {"prompt_tokens": len(prompt) // 4, "completion_tokens": len(text) // 4,
                               "total_tokens": len(prompt) // 4 + len(text) // 4}}


@pytest.fixture
def stubs():
    made = []

    def make(**kw):
        s = QwenStub(**kw)
        made.append(s)
        return s
    yield make
    for s in made:
        s.close()


def _qclient(stub, **kw):
    pytest.importorskip("jinja2")
    kw.setdefault("sleep", lambda s: None)
    kw.setdefault("timeout", 10)
    return QwenCompletionsClient(stub.url, "Qwen/Qwen3-4B", qc.jinja_render(FIXTURE), **kw)


@pytest.mark.parametrize("policy", ["tone_reader", "always_walk", "ladder"])
def test_stub_end_to_end_matches_scripted(stubs, policy):
    stub = stubs(policy=policy, seeds=range(8), end_token="<|im_end|>")
    c = _qclient(stub)
    for seed in range(8):
        rec = run_episode(c, seed, model="stub")
        ref = BASELINES[policy](Episode(seed))
        assert rec["status"] == "done", (seed, rec["error"])
        assert rec["score"] == ref.score() and rec["tool_errors"] == 0
        assert rec["final_terms"] == (ref.deal.as_dict() if ref.deal is not None else None)
        a = [m for m in rec["messages"] if m["role"] == "assistant"]
        assert all(m["reasoning_content"].startswith("turn ") and m["raw_text"] for m in a)
        assert rec["usage"]["completion_tokens"] > 0
    b = stub.requests[0]["body"]
    assert stub.requests[0]["path"] == "/v1/completions"
    assert b["stop"] == ["<|im_end|>"] and b["skip_special_tokens"] is False
    assert (b["temperature"], b["top_p"], b["top_k"], b["max_tokens"]) == (0.6, 0.95, 20, 2048)
    assert b["model"] == "Qwen/Qwen3-4B" and b["prompt"].endswith("<|im_start|>assistant\n")
    # later prompts carry earlier tool calls and their results
    if policy != "always_walk":  # always_walk ends on turn 1
        assert any("<tool_response>" in r["body"]["prompt"] and
                   '<tool_call>\n{"name": "get_forecast", "arguments": {}}\n</tool_call>' in r["body"]["prompt"]
                   for r in stub.requests)


def test_stub_retry_on_500(stubs):
    stub = stubs(policy="always_walk", seeds=range(3), fail_first=2)
    sleeps = []
    c = _qclient(stub, sleep=sleeps.append)
    rec = run_episode(c, 1)
    assert rec["status"] == "done" and rec["api_retries"] == 2 and len(sleeps) == 2
    stub2 = stubs(policy="always_walk", seeds=range(3), fail_first=10)
    with pytest.raises(ApiError) as ei:
        _qclient(stub2, retries=1).complete([{"role": "system", "content": Episode(0).agent_brief()}], TOOL_SPECS)
    assert ei.value.status == 500 and ei.value.attempts == 2


def test_stub_truncated_thinking_gets_nudge(stubs):
    stub = stubs(policy="tone_reader", seeds=range(4), truncate_first_turn=[2])
    rec = run_episode(_qclient(stub), 2)
    ref = BASELINES["tone_reader"](Episode(2))
    assert rec["status"] == "done" and rec["score"] == ref.score() and rec["text_only_turns"] == 1
    first = rec["messages"][2]
    assert first["truncated_thinking"] is True and first["finish_reason"] == "length" and not first["tool_calls"]
    assert rec["messages"][3] == {"role": "user", "content": NUDGE}


def test_context_cap_cuts_max_tokens(stubs):
    stub = stubs(policy="always_walk", seeds=range(2))
    render = qc.jinja_render(FIXTURE)
    render2 = lambda conv, tools, think: render(conv, tools, think)
    render2.count_tokens = lambda text: 15_000
    c = QwenCompletionsClient(stub.url, "m", render2, context_len=16384, sleep=lambda s: None)
    run_episode(c, 0)
    assert stub.requests[0]["body"]["max_tokens"] == 1384
    render2.count_tokens = lambda text: 16_300
    rec = run_episode(c, 1)
    assert rec["status"] == "abandoned" and rec["abandon_reason"] == "context_full" and rec["score"] == 0.0
    assert "context full" in rec["error"] and len(stub.requests) == 1  # nothing sent for the full prompt


def test_client_thread_safe_under_run_many(stubs, tmp_path):
    from one_deal.runs import load_records, run_many
    stub = stubs(policy="tone_reader", seeds=range(12))
    r = run_many(_qclient(stub), range(12), tmp_path / "r", workers=6, model_name="stub", log=lambda *_: None)
    assert r["written"] == 12 and r["errors"] == 0
    for rec in load_records(tmp_path / "r"):
        assert rec["score"] == BASELINES["tone_reader"](Episode(rec["seed"])).score()


# ------------------------------------------------------------------ HFBatchClient queue (fake model)

def _echo_render(conv, tools, think):
    return conv[-1]["content"]


def test_hf_batch_concurrent_callers_get_their_own_answers():
    seen = []

    def gen(prompts):
        seen.append(list(prompts))
        time.sleep(0.15)
        return [(f"<think>{p}</think>\nanswer {p}<|im_end|>", 10 + i, 5) for i, p in enumerate(prompts)]

    c = HFBatchClient("fake", 0, render=_echo_render, batch_generate=gen, max_batch=4, max_wait_ms=100)
    out = {}

    def call(i):
        out[i] = c.complete([{"role": "user", "content": f"q{i}"}], [])
    ths = [threading.Thread(target=call, args=(i,)) for i in range(10)]
    for t in ths:
        t.start()
    for t in ths:
        t.join(10)
    c.close()
    assert sorted(out) == list(range(10))
    for i, m in out.items():
        assert m["content"] == f"answer q{i}" and m["reasoning_content"] == f"q{i}"
        assert m["usage"]["completion_tokens"] == 5 and m["usage"]["total_tokens"] == m["usage"]["prompt_tokens"] + 5
    assert sum(len(b) for b in seen) == 10 and max(len(b) for b in seen) > 1
    assert all(len(b) <= 4 for b in seen)


def test_hf_batch_worker_exception_reaches_callers():
    def gen(prompts):
        raise ValueError("CUDA out of memory (fake)")
    c = HFBatchClient("fake", 0, render=_echo_render, batch_generate=gen, max_wait_ms=20)
    errs = []

    def call():
        try:
            c.complete([{"role": "user", "content": "q"}], [])
        except RuntimeError as e:
            errs.append(e)
    ths = [threading.Thread(target=call) for _ in range(3)]
    for t in ths:
        t.start()
    for t in ths:
        t.join(5)
    assert not any(t.is_alive() for t in ths) and len(errs) == 3
    assert all(isinstance(e.__cause__, ValueError) and "out of memory" in str(e) for e in errs)
    # the runner turns it into an error episode, not a crash
    rec = run_episode(c, 0)
    assert rec["status"] == "error" and "out of memory" in rec["error"]
    c.close()


def test_hf_batch_wrong_result_count_and_close():
    c = HFBatchClient("fake", 0, render=_echo_render, batch_generate=lambda ps: [], max_wait_ms=10)
    with pytest.raises(RuntimeError, match="0 results"):
        c.complete([{"role": "user", "content": "q"}], [])
    c.close()
    assert not c._thread.is_alive()
    with pytest.raises(RuntimeError, match="closed"):
        c.complete([{"role": "user", "content": "q"}], [])
    c.close()  # twice is fine


def test_hf_batch_plays_episodes(tmp_path):
    from one_deal.runs import run_many
    walk = '<think>no</think>\n<tool_call>\n{"name": "walk_away", "arguments": {}}\n</tool_call>'
    c = HFBatchClient("fake", 0, render=_echo_render, max_batch=8,
                      batch_generate=lambda ps: [(walk, 100, 20) for _ in ps])
    r = run_many(c, range(6), tmp_path / "hf", workers=6, model_name="fake", log=lambda *_: None)
    c.close()
    assert r["written"] == 6 and r["errors"] == 0


# ------------------------------------------------------------------ run stages (stub backend)

def _stub_backend(stubs):
    def factory(ctx, spec):  # one stub server per model, like one vLLM server per GPU
        import first_run as fr
        stub = stubs(policy="tone_reader", seeds=range(6), truncate_first_turn=[1])
        return {"tag": spec["tag"], "model": spec["model"], "backend": "vllm",
                "client": _qclient(stub, **fr.SAMPLING), "proc": None, "log_path": None, "notes": ["stub"]}
    return factory


@pytest.mark.parametrize("n_gpus", [2, 1])
def test_first_run_stages_end_to_end(stubs, tmp_path, capsys, n_gpus):
    import first_run as fr
    ctx = fr.Ctx(work=tmp_path, start=time.time(), budget_min=60, commit="abc+dirty", n_gpus=n_gpus,
                 vllm_ok=True, torch_ok=True, versions={"vllm": "x", "torch_before": "y"},
                 full_seeds=range(6), full_workers=3, reserve_min=1, backend_factory=_stub_backend(stubs))
    ctx.stage("4", lambda: fr.stage_backends(ctx))
    ctx.stage("5", lambda: fr.stage_smoke(ctx))
    ctx.stage("6", lambda: fr.stage_full(ctx))
    ctx.stage("7", lambda: fr.stage_reports(ctx))
    if ctx.sequential:
        ctx.stage("r", lambda: fr.release_active(ctx))
        fr.run_remaining_sequential(ctx)
    summ = fr.finalize(ctx)
    out = capsys.readouterr().out
    assert ctx.errors == []
    assert "--- transcript: seed 0" in out and "TRUNCATED THINKING" not in out.split("--- transcript")[1][:200]
    assert "truncated-thinking turns 1" in out
    saved = json.loads((tmp_path / "summary.json").read_text())
    assert set(saved["models"]) == {"qwen3-4b", "qwen3-1.7b"}
    for tag, d in saved["models"].items():
        assert d["backend"] == "vllm" and d["n_scored"] == 6 and d["errors"] == 0
        assert abs(d["mean"] - sum(BASELINES["tone_reader"](Episode(s)).score() for s in range(6)) / 6) < 1e-12
        assert d["truncated_thinking_turns"] == 1 and d["tool_error_rate"] == 0
        rep = (tmp_path / "runs" / tag / "report.txt").read_text()
        assert rep.startswith(f"model {d['model']}   backend vllm   commit abc+dirty")
        cfg = json.loads((tmp_path / "runs" / tag / "config.json").read_text())
        assert cfg["backend"] == "vllm" and cfg["commit"] == "abc+dirty" and cfg["sampling"]["top_k"] == 20
        assert cfg["vllm_version"] == "x" and cfg["enable_thinking"] is True
        assert cfg["sampling"]["max_tokens"] == 4096
        want_w = {"qwen3-4b": 8, "qwen3-1.7b": 16}[tag]
        assert cfg["workers"] == want_w and d["workers"] == want_w
        assert d["context_full"] == 0 and d["abandoned_by_reason"] == {}
    assert summ["total_minutes"] >= 0 and (tmp_path / "logs").is_dir()


def test_first_run_budget_skip_and_failing_stage(tmp_path, capsys):
    import first_run as fr
    ctx = fr.Ctx(work=tmp_path, start=time.time() - 3600, budget_min=61, commit="c", n_gpus=2,
                 vllm_ok=False, torch_ok=False, versions={})
    assert ctx.stage("4", lambda: fr.stage_backends(ctx), need_min=10) is None
    assert ctx.stage("boom", lambda: 1 / 0) is None and "ZeroDivisionError" in ctx.errors[0]
    fr.finalize(ctx)
    s = json.loads((tmp_path / "summary.json").read_text())
    assert s["models"]["qwen3-4b"]["n_scored"] == 0 and s["stage_errors"]
    assert "SKIPPED" in capsys.readouterr().out


def test_no_torch_no_vllm_skips_model(tmp_path):
    import first_run as fr
    ctx = fr.Ctx(work=tmp_path, start=time.time(), budget_min=60, commit="c", n_gpus=2,
                 vllm_ok=False, torch_ok=False, versions={})
    e = fr.make_backend(ctx, ctx.models[0])
    assert e["client"] is None and e["backend"] is None and "torch broken" in "; ".join(e["notes"])


# ------------------------------------------------------------------ notebook builder

@pytest.fixture(scope="module")
def built(tmp_path_factory):
    import build
    d = tmp_path_factory.mktemp("nb")
    nb_path, meta_path, commit = build.build_first_run(ROOT, d)
    return json.loads(nb_path.read_text()), json.loads(meta_path.read_text()), nb_path.read_text(), commit


def _payload(nb):
    src = "".join(nb["cells"][3]["source"])
    return re.search(r'PAYLOAD = "([A-Za-z0-9+/=]+)"', src).group(1)


def test_build_metadata(built):
    nb, meta, _, _ = built
    assert meta["id"] == "shlydv/one-deal-first-run" and meta["title"] == "one-deal-first-run"
    assert meta["kernel_type"] == "notebook" and meta["language"] == "python"
    assert meta["is_private"] is True and meta["enable_gpu"] is True and meta["enable_internet"] is True
    assert meta["machine_shape"] == "NvidiaTeslaT4" and meta["code_file"] == "01_first_run.ipynb"
    for k in ("dataset_sources", "competition_sources", "kernel_sources", "model_sources"):
        assert meta[k] == []
    assert nb["nbformat"] == 4 and all(c["cell_type"] in ("code", "markdown") for c in nb["cells"])


def test_build_cells_compile_and_stamp(built):
    nb, _, _, commit = built
    code = [c for c in nb["cells"] if c["cell_type"] == "code"]
    for c in code:
        compile("".join(c["source"]), "<cell>", "exec")
    first = "".join(code[0]["source"])
    assert f'COMMIT = "{commit}"' in first and commit and "BUDGET_MIN = 110" in first


def test_build_no_local_paths(built):
    nb, _, text, _ = built
    home = str(Path.home())
    assert home not in text and "/Users/" not in text and str(ROOT) not in text
    raw = io.BytesIO(base64.b64decode(_payload(nb)))
    with tarfile.open(fileobj=raw, mode="r:gz") as tf:
        for m in tf.getmembers():
            assert not m.name.startswith("/") and m.uname == "" and m.gname == ""
            data = tf.extractfile(m).read().decode()
            assert home not in data and "/Users/" not in data, m.name


def test_build_payload_unpacks_and_imports(built, tmp_path):
    nb, _, _, _ = built
    with tarfile.open(fileobj=io.BytesIO(base64.b64decode(_payload(nb))), mode="r:gz") as tf:
        tf.extractall(tmp_path, filter="data")
    code = ("import sys; sys.path[:0] = [sys.argv[1] + '/src', sys.argv[1] + '/kaggle']\n"
            "import one_deal, qwen_client, first_run\n"
            "from one_deal.agent import run_episode\n"
            "print(run_episode.__module__, qwen_client.parse_qwen_output('<think>a</think>hi')['content'])")
    p = subprocess.run([sys.executable, "-I", "-c", code, str(tmp_path)], capture_output=True, text=True,
                       cwd=tmp_path, timeout=60)
    assert p.returncode == 0, p.stderr
    assert p.stdout.split() == ["one_deal.agent", "hi"]


def test_build_setup_and_unpack_cells_run(built, tmp_path):
    """Cells 1 and 3 run as-is outside Kaggle (work dir from ONE_DEAL_WORK; no GPU)."""
    nb, _, _, _ = built
    code = [("".join(c["source"])) for c in nb["cells"] if c["cell_type"] == "code"]
    script = code[0] + "\n" + code[2] + "\nprint('CTX_OK', CTX is not None, CTX.sequential, N_GPUS)\n"
    (tmp_path / "s.py").write_text(script)
    env = {**os.environ, "ONE_DEAL_WORK": str(tmp_path / "work"), "PATH": os.environ.get("PATH", "")}
    env.pop("PYTHONPATH", None)
    p = subprocess.run([sys.executable, "-I", str(tmp_path / "s.py")], capture_output=True, text=True,
                       env=env, cwd=tmp_path, timeout=120)
    assert p.returncode == 0, p.stderr
    assert "commit" in p.stdout and "imported one_deal, qwen_client, first_run" in p.stdout
    assert re.search(r"CTX_OK True (True|False) \d+", p.stdout), p.stdout
    assert (tmp_path / "work" / "repo" / "src" / "one_deal" / "agent.py").exists()


def test_build_is_reproducible(tmp_path):
    import build
    a = build.make_payload(ROOT)
    assert a == build.make_payload(ROOT)


# ------------------------------------------------------------------ old reasoning is not resent

def _many_turns_history(n_turns=6, seed=3):
    replies = iter([parse_qwen_output(_qwen_text([("get_status", {})], f"REASON-{k}")) for k in range(1, n_turns + 1)]
                   + [parse_qwen_output(_qwen_text([("walk_away", {})], "REASON-END"))])

    class C:
        def complete(self, messages, tools):
            return next(replies)
    rec = run_episode(C(), seed)
    hist = rec["messages"][:2 + 2 * n_turns]  # system, user, then n_turns x (assistant, tool)
    assert [m["role"] for m in hist[2:]] == ["assistant", "tool"] * n_turns
    return rec, hist


def test_keep_reasoning_turns_trims_prompt_only():
    pytest.importorskip("jinja2")
    import copy
    rec, hist = _many_turns_history(6)
    before = copy.deepcopy(hist)
    render = qc.jinja_render(FIXTURE)
    p1 = render(to_template_messages(hist), TOOL_SPECS, True)  # default keep_reasoning_turns=1
    assert p1.count("<think>") == 1 and "REASON-6" in p1
    assert all(f"REASON-{k}" not in p1 for k in range(1, 6))
    assert p1.count("<tool_call>\n{\"name\": \"get_status\"") == 6  # calls are all still there
    p0 = render(to_template_messages(hist, keep_reasoning_turns=0), TOOL_SPECS, True)
    assert "<think>" not in p0 and "REASON-" not in p0
    p3 = render(to_template_messages(hist, keep_reasoning_turns=3), TOOL_SPECS, True)
    assert p3.count("<think>") == 3 and "REASON-4" in p3 and "REASON-3" not in p3
    assert hist == before  # the history itself is untouched
    stored = [m["reasoning_content"] for m in rec["messages"] if m["role"] == "assistant"]
    assert stored == [f"REASON-{k}" for k in range(1, 7)] + ["REASON-END"]


def test_client_sends_one_think_block_and_saves_all(stubs, tmp_path):
    from one_deal.runs import load_records, run_many
    stub = stubs(policy="tone_reader", seeds=range(4))
    c = _qclient(stub)
    assert c.settings()["keep_reasoning_turns"] == 1
    run_many(c, range(4), tmp_path / "k", workers=2, model_name="stub", config={"sampling": c.settings()},
             log=lambda *_: None)
    assert all(r["body"]["prompt"].count("<think>") <= 1 for r in stub.requests)
    assert any(r["body"]["prompt"].count("<think>") == 1 for r in stub.requests)
    cfg = json.loads((tmp_path / "k" / "config.json").read_text())
    assert cfg["sampling"]["keep_reasoning_turns"] == 1
    for rec in load_records(tmp_path / "k"):
        a = [m for m in rec["messages"] if m["role"] == "assistant"]
        assert len(a) >= 2 and all(m["reasoning_content"].startswith("turn ") for m in a)
    hf = HFBatchClient("fake", 0, render=_echo_render, batch_generate=lambda ps: [], keep_reasoning_turns=0)
    assert hf.settings()["keep_reasoning_turns"] == 0
    hf.close()


def test_long_episode_prompt_stays_small(stubs):
    """Fake ~1,500-token thinking (6,000 chars at ~4 chars/token) on every turn of a long
    scripted episode: with keep_reasoning_turns=1 the largest prompt stays far below 16k tokens;
    resending every turn's thinking grows by one block per turn."""
    pad = 6000
    seeds = [sd for sd in range(40) if len(BASELINES["tone_reader"](Episode(sd)).transcript) >= 13][:1]
    assert seeds  # a seed that uses all 6 messages
    sd = seeds[0]
    sizes = {}
    for keep in (1, 99):
        stub = stubs(policy="tone_reader", seeds=[sd], think_pad=pad)
        rec = run_episode(_qclient(stub, keep_reasoning_turns=keep), sd)
        assert rec["status"] == "done" and rec["model_turns"] == 6
        sizes[keep] = max(len(r["body"]["prompt"]) for r in stub.requests)
    assert sizes[1] < 16_000 * 4 / 3  # chars; well under 16k tokens even at 3 chars/token
    assert sizes[1] < 25_000
    assert sizes[99] - sizes[1] > 4 * pad  # the old behaviour: 5 earlier thinking blocks resent


def test_first_run_workers_default_and_context_full_summary(stubs, tmp_path):
    import first_run as fr
    models = [{"model": "Qwen/Qwen3-4B", "tag": "a", "gpu": 0, "port": 1},
              {"model": "Qwen/Qwen3-1.7B", "tag": "b", "gpu": 1, "port": 2, "workers": 2}]

    def factory(ctx, spec):
        stub = stubs(policy="tone_reader", seeds=range(4))
        render = qc.jinja_render(FIXTURE)
        r2 = lambda conv, tools, think: render(conv, tools, think)
        # "b" runs out of context on its third model call of every episode
        r2.count_tokens = (lambda text: 16_300 if text.count("<|im_start|>assistant") >= 3 else 100) \
            if spec["tag"] == "b" else (lambda text: 100)
        client = QwenCompletionsClient(stub.url, spec["model"], r2, context_len=16384, sleep=lambda s: None)
        return {"tag": spec["tag"], "model": spec["model"], "backend": "vllm", "client": client,
                "proc": None, "log_path": None, "notes": []}
    pytest.importorskip("jinja2")
    ctx = fr.Ctx(work=tmp_path, start=time.time(), budget_min=60, commit="c", n_gpus=2, vllm_ok=True,
                 torch_ok=True, versions={}, models=models, full_seeds=range(4), full_workers=3,
                 reserve_min=1, backend_factory=factory)
    fr.stage_backends(ctx)
    fr.stage_full(ctx)
    s = fr.finalize(ctx)
    assert s["models"]["a"]["workers"] == 3 and s["models"]["b"]["workers"] == 2
    assert json.loads((tmp_path / "runs" / "a" / "config.json").read_text())["workers"] == 3
    b = s["models"]["b"]
    assert b["n_scored"] == 4 and b["errors"] == 0 and b["context_full"] == 4
    assert b["abandoned_by_reason"] == {"context_full": 4} and b["mean"] == 0.0
    assert "context_full 4" in report(tmp_path / "runs" / "b", with_baselines=False)
