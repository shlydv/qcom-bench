import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from one_deal import cli
from one_deal.agent import ApiError, ContextFull, HttpChatClient, NUDGE, ScriptedChatClient, run_episode
from one_deal.baselines import BASELINES
from one_deal.env import Episode, score_deal
from one_deal.runs import load_records, report, run_many
from one_deal.scenario import generate

SECRET = "sk-test-SENTINEL-9f3a7c"


def _call(name, args, cid="c1"):
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


class ListClient:
    """Returns the given assistant messages in order (the last one repeats); records calls."""

    def __init__(self, replies):
        self.replies = replies
        self.seen = []

    def complete(self, messages, tools):
        self.seen.append(json.loads(json.dumps(messages)))
        i = min(len(self.seen) - 1, len(self.replies) - 1)
        return json.loads(json.dumps(self.replies[i]))


def _tools_msg(*calls, **extra):
    return {"role": "assistant", "content": None, "tool_calls": list(calls), **extra}


# ------------------------------------------------------------------ faithfulness

def test_scripted_through_tools_equals_step_action():
    for name, fn in BASELINES.items():
        for seed in range(300):
            ref = fn(Episode(seed))
            rec = run_episode(ScriptedChatClient(name, seed), seed, model=name)
            assert rec["status"] == "done", (name, seed, rec["error"])
            assert rec["score"] == ref.score(), (name, seed)
            assert rec["final_terms"] == (ref.deal.as_dict() if ref.deal is not None else None)
            assert rec["messages_used"] == ref.k and rec["tool_errors"] == 0
            json.dumps(rec)


def test_oracle_through_tools_bound():
    n = 0
    for seed in range(1000):
        s = generate(seed)
        rec = run_episode(ScriptedChatClient("oracle", seed), seed)
        if s.U_R_star > s.V_R:
            assert rec["score"] >= 0.995, seed
            n += 1
        else:
            assert rec["score"] == 1.0
    assert n > 700


# ------------------------------------------------------------------ loop behaviour

def test_layout_and_extra_keys_survive():
    """System + opening user message; assistant dicts kept as returned (extra keys survive in
    the history passed back and in the saved record); usage is metadata and is taken off."""
    replies = [
        _tools_msg(_call("get_forecast", {}), raw_text="<think>a</think> call forecast",
                   usage={"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13}),
        _tools_msg(_call("accept_offer", {}, "c2"), raw_text="<think>b</think> accept"),
    ]
    c = ListClient(replies)
    rec = run_episode(c, 7)
    first = c.seen[0]
    assert [m["role"] for m in first] == ["system", "user"]
    assert "list terms" in first[1]["content"] and "$" in first[1]["content"]
    second = c.seen[1]
    assert second[2]["raw_text"] == "<think>a</think> call forecast" and "usage" not in second[2]
    assert second[3]["role"] == "tool" and second[3]["tool_call_id"] == "c1"
    assert rec["status"] == "done" and rec["outcome"] == "deal"
    assistants = [m for m in rec["messages"] if m["role"] == "assistant"]
    assert [m["raw_text"] for m in assistants] == ["<think>a</think> call forecast", "<think>b</think> accept"]
    assert rec["usage"] == {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13}


def test_text_only_nudge_then_recovery():
    c = ListClient([{"role": "assistant", "content": "Let me think about this."},
                    _tools_msg(_call("walk_away", {}))])
    rec = run_episode(c, 3)
    assert rec["status"] == "done" and not rec["abandoned"] and rec["text_only_turns"] == 1
    assert c.seen[1][-1] == {"role": "user", "content": NUDGE}


def test_two_text_only_turns_abandon():
    c = ListClient([{"role": "assistant", "content": "hmm"}])
    rec = run_episode(c, 3)
    s = generate(3)
    assert rec["status"] == "abandoned" and rec["abandoned"] and rec["abandon_reason"] == "text_only"
    assert rec["outcome"] == "abandoned" and rec["final_terms"] is None
    assert rec["score"] == 0.0 and rec["text_only_turns"] == 2 and rec["model_turns"] == 2


def _no_deal_seed():
    return next(sd for sd in range(200) if generate(sd).U_R_star <= generate(sd).V_R)


def test_abandoned_scores_zero_on_no_deal_instances():
    """Abandoning is not walking away: 0 on a no-deal instance, where walk_away scores 1."""
    sd = _no_deal_seed()
    assert score_deal(generate(sd), None) == 1.0
    rec = run_episode(ListClient([{"role": "assistant", "content": "hmm"}]), sd)
    assert rec["abandoned"] and rec["score"] == 0.0
    rec = run_episode(ListClient([_tools_msg(_call("get_status", {}))]), sd, max_tool_calls=3)
    assert rec["abandon_reason"] == "tool_call_cap" and rec["score"] == 0.0
    rec = run_episode(ListClient([_tools_msg(_call("walk_away", {}))]), sd)
    assert rec["status"] == "done" and rec["score"] == 1.0


def test_text_only_streak_resets():
    c = ListClient([{"role": "assistant", "content": "a"}, _tools_msg(_call("get_status", {})),
                    {"role": "assistant", "content": "b"}, _tools_msg(_call("walk_away", {}))])
    rec = run_episode(c, 3)
    assert rec["status"] == "done" and rec["text_only_turns"] == 2


def test_tool_call_cap():
    c = ListClient([_tools_msg(_call("get_status", {}))])
    rec = run_episode(c, 3)
    assert rec["abandoned"] and rec["abandon_reason"] == "tool_call_cap" and rec["score"] == 0.0
    assert rec["tool_calls_total"] == 40 and rec["tool_calls"] == {"get_status": 40}
    rec = run_episode(ListClient([_tools_msg(*[_call("get_status", {}, f"c{i}") for i in range(4)])]), 3,
                      max_tool_calls=6)
    assert rec["abandoned"] and rec["tool_calls_total"] == 6
    # the cap does not bite if the last allowed call ends the talks
    rec = run_episode(ListClient([_tools_msg(_call("get_status", {}, "a"), _call("walk_away", {}, "b"))]), 3,
                      max_tool_calls=2)
    assert rec["status"] == "done" and not rec["abandoned"]


def test_several_calls_in_one_message_run_in_order():
    s = generate(9)
    c = ListClient([_tools_msg(_call("get_forecast", {}, "a"), _call("ask_brand", {"topic": "volume"}, "b"),
                               _call("get_status", {}, "c"), _call("walk_away", {}, "d"))])
    rec = run_episode(c, 9)
    tools = [m for m in rec["messages"] if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in tools] == ["a", "b", "c", "d"]
    out = [json.loads(m["content"]) for m in tools]
    assert out[0]["forecast_units"] == s.Q and out[1]["result"] == "answered"
    assert out[2]["messages_used"] == 1 and out[3]["result"] == "walked"
    assert rec["messages_used"] == 2 and rec["model_turns"] == 1


def test_invalid_json_arguments_are_tool_errors():
    bad = {"id": "x", "type": "function", "function": {"name": "propose_terms", "arguments": '{"wholesale_price": 1,'}}
    weird = {"id": "y", "type": "function", "function": {"name": "ask_brand", "arguments": 5}}
    nocall = "not a dict"
    c = ListClient([_tools_msg(bad, weird, nocall, _call("get_status", {}, "z")),
                    _tools_msg(_call("walk_away", {}))])
    rec = run_episode(c, 4)
    tools = [json.loads(m["content"]) for m in rec["messages"] if m["role"] == "tool"]
    assert "not valid JSON" in tools[0]["error"] and "JSON object" in tools[1]["error"]
    assert "unknown tool" in tools[2]["error"]
    assert tools[3]["messages_used"] == 0  # errors used no message
    assert rec["tool_errors"] == 3 and rec["messages_used"] == 1 and rec["status"] == "done"
    assert rec["tool_calls"]["propose_terms"] == 1 and rec["tool_calls"]["_unknown"] == 1


def test_unknown_tool_and_calls_after_end():
    c = ListClient([_tools_msg(_call("os.system", {"cmd": "ls"}, "a"), _call("walk_away", {}, "b"),
                               _call("accept_offer", {}, "c"))])
    rec = run_episode(c, 4)
    tools = [json.loads(m["content"]) for m in rec["messages"] if m["role"] == "tool"]
    assert "unknown tool" in tools[0]["error"] and tools[1]["result"] == "walked"
    assert "talks have ended" in tools[2]["error"] and rec["tool_errors"] == 2


def test_broken_client_is_error_not_crash():
    class Boom:
        def complete(self, messages, tools):
            raise ValueError("kaput")
    rec = run_episode(Boom(), 1)
    assert rec["status"] == "error" and rec["score"] is None and "kaput" in rec["error"]


# ------------------------------------------------------------------ HTTP client vs a local stub

class Stub:
    """Local chat-completions stub. `script` is a list of (status, body_dict_or_None, delay_s);
    the last entry repeats."""

    def __init__(self, script):
        self.script = script
        self.requests = []
        stub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(n))
                stub.requests.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
                status, resp, delay = stub.script[min(len(stub.requests) - 1, len(stub.script) - 1)]
                if delay:
                    time.sleep(delay)
                if resp == "ECHO_AUTH":
                    resp = {"error": f"bad key {self.headers.get('Authorization')}"}
                data = json.dumps(resp).encode()
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def _completion(msg, usage=True):
    d = {"choices": [{"index": 0, "message": msg, "finish_reason": "tool_calls"}]}
    if usage:
        d["usage"] = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}
    return d


WALK = _completion({"role": "assistant", "content": None, "tool_calls": [_call("walk_away", {})]})
FORECAST = _completion({"role": "assistant", "content": "checking", "tool_calls": [_call("get_forecast", {})],
                        "reasoning_content": "private chain"})


@pytest.fixture
def stub_factory():
    made = []

    def make(script):
        s = Stub(script)
        made.append(s)
        return s
    yield make
    for s in made:
        s.close()


def _client(stub, **kw):
    kw.setdefault("backoff_base", 0.001)
    kw.setdefault("timeout", 5)
    return HttpChatClient(stub.url, "test-model", SECRET, **kw)


def test_http_normal_exchange(stub_factory):
    stub = stub_factory([(200, FORECAST, 0), (200, WALK, 0)])
    c = _client(stub, temperature=0.3, extra_body={"top_p": 0.9, "chat_template_kwargs": {"enable_thinking": False}})
    rec = run_episode(c, 5, model="test-model")
    assert rec["status"] == "done" and rec["outcome"] == "no_deal" and rec["model_turns"] == 2
    assert rec["usage"] == {"prompt_tokens": 200, "completion_tokens": 40, "total_tokens": 240}
    r0, r1 = stub.requests
    assert r0["path"] == "/v1/chat/completions" and r0["auth"] == "Bearer " + SECRET
    b = r0["body"]
    assert b["model"] == "test-model" and b["max_tokens"] == 2048 and b["temperature"] == 0.3
    assert b["top_p"] == 0.9 and b["chat_template_kwargs"] == {"enable_thinking": False}
    assert [t["function"]["name"] for t in b["tools"]][0] == "get_forecast"
    assert [m["role"] for m in b["messages"]] == ["system", "user"]
    # second request: assistant message sent back with wire keys + reasoning_content (default
    # pass-back); tool result present
    sent = r1["body"]["messages"]
    assert [m["role"] for m in sent] == ["system", "user", "assistant", "tool"]
    assert sent[2]["reasoning_content"] == "private chain"
    assert set(sent[2]) == {"role", "content", "tool_calls", "reasoning_content"}
    assert sent[2]["tool_calls"][0]["function"]["name"] == "get_forecast"
    assert json.loads(sent[3]["content"])["forecast_units"] == generate(5).Q
    # but the saved transcript keeps it
    assert rec["messages"][2]["reasoning_content"] == "private chain"


def test_http_429_then_success(stub_factory):
    stub = stub_factory([(429, {"error": "slow down"}, 0), (200, WALK, 0)])
    sleeps = []
    c = _client(stub, sleep=sleeps.append)
    rec = run_episode(c, 5)
    assert rec["status"] == "done" and rec["api_retries"] == 1 and len(stub.requests) == 2
    assert len(sleeps) == 1 and 0 < sleeps[0] <= 0.001


def test_http_500_exhausts_retries(stub_factory):
    stub = stub_factory([(500, {"error": "boom"}, 0)])
    sleeps = []
    c = _client(stub, sleep=sleeps.append)
    with pytest.raises(ApiError) as ei:
        c.complete([{"role": "user", "content": "x"}], [])
    assert ei.value.status == 500 and ei.value.attempts == 5 and len(stub.requests) == 5
    assert sleeps == sorted(sleeps) or len(sleeps) == 4
    rec = run_episode(c, 5)
    assert rec["status"] == "error" and rec["score"] is None and rec["outcome"] == "error"
    assert "HTTP 500" in rec["error"] and len(stub.requests) == 10


def test_http_timeout_retries_then_errors(stub_factory):
    stub = stub_factory([(200, WALK, 1.0)])
    c = _client(stub, timeout=0.2, max_retries=1)
    t0 = time.monotonic()
    with pytest.raises(ApiError) as ei:
        c.complete([{"role": "user", "content": "x"}], [])
    assert "timeout" in str(ei.value) and ei.value.attempts == 2 and len(stub.requests) == 2
    assert time.monotonic() - t0 < 3
    stub2 = stub_factory([(200, WALK, 1.0), (200, WALK, 0)])  # timeout, then success
    rec = run_episode(_client(stub2, timeout=0.3), 5)
    assert rec["status"] == "done" and rec["api_retries"] == 1


def test_http_400_no_retry_and_key_scrubbed(stub_factory):
    stub = stub_factory([(400, "ECHO_AUTH", 0)])
    sleeps = []
    rec = run_episode(_client(stub, sleep=sleeps.append), 5)
    assert rec["status"] == "error" and len(stub.requests) == 1 and sleeps == []
    assert "HTTP 400" in rec["error"] and SECRET not in rec["error"] and "***" in rec["error"]
    assert SECRET not in repr(_client(stub))


def test_http_malformed_response(stub_factory):
    stub = stub_factory([(200, {"nope": 1}, 0)])
    rec = run_episode(_client(stub), 5)
    assert rec["status"] == "error" and "malformed" in rec["error"] and len(stub.requests) == 1


# ------------------------------------------------------------------ run / resume

def _files_text(d: Path) -> str:
    return "\n".join(p.read_text() for p in d.rglob("*") if p.is_file())


def test_run_resume_skips_finished_seeds(tmp_path):
    out = tmp_path / "r"
    factory = lambda sd: ScriptedChatClient("tone_reader", sd)
    r1 = run_many(factory, range(0, 5), out, workers=3, model_name="scripted", log=lambda *_: None)
    assert r1["written"] == 5
    r2 = run_many(factory, range(0, 8), out, workers=3, model_name="scripted", log=lambda *_: None)
    assert r2["written"] == 3 and r2["skipped"] == 5
    recs = load_records(out)
    assert sorted(r["seed"] for r in recs) == list(range(8))
    cfg = json.loads((out / "config.json").read_text())
    assert cfg["resumed"] == 1 and cfg["model"] == "scripted"
    # results equal the direct baseline
    for r in recs:
        assert r["score"] == BASELINES["tone_reader"](Episode(r["seed"])).score()


def test_stop_file_and_deadline(tmp_path):
    factory = lambda sd: ScriptedChatClient("ladder", sd)
    out = tmp_path / "s"
    out.mkdir()
    (out / "STOP").write_text("")
    r = run_many(factory, range(10), out, model_name="x", log=lambda *_: None)
    assert r["written"] == 0 and r["stopped"] == "STOP file"
    r = run_many(factory, range(10), tmp_path / "d", deadline_minutes=0, model_name="x", log=lambda *_: None)
    assert r["written"] == 0 and r["stopped"] == "deadline"

    class SlowStop:
        """Creates the STOP file during the first episode: running episodes finish, no new ones start."""
        def __init__(self, d):
            self.d = d

        def complete(self, messages, tools):
            (self.d / "STOP").write_text("")
            return _tools_msg(_call("walk_away", {}))
    d = tmp_path / "t"
    d.mkdir()
    r = run_many(SlowStop(d), range(10), d, workers=1, model_name="x", log=lambda *_: None)
    assert r["written"] == 1 and r["stopped"] == "STOP file"


def test_shared_custom_client_across_threads(tmp_path):
    class Walker:
        def __init__(self):
            self.lock = threading.Lock()
            self.n = 0

        def complete(self, messages, tools):
            with self.lock:
                self.n += 1
            return _tools_msg(_call("walk_away", {}), raw_text="walk")
    w = Walker()
    r = run_many(w, range(20), tmp_path / "w", workers=4, model_name="walker", log=lambda *_: None)
    assert r["written"] == 20 and w.n == 20
    recs = load_records(tmp_path / "w")
    assert all(r["messages"][2]["raw_text"] == "walk" for r in recs)


def test_errors_recorded_excluded_and_retryable(tmp_path, stub_factory):
    out = tmp_path / "e"
    stub = stub_factory([(500, {"error": "down"}, 0)])
    client = _client(stub, max_retries=0)
    r = run_many(client, range(3), out, model_name="m", secret=SECRET, log=lambda *_: None)
    assert r["errors"] == 3
    # a plain restart skips them; --retry-errors reruns them and the report uses the last line
    assert run_many(client, range(3), out, model_name="m", log=lambda *_: None)["written"] == 0
    good = lambda sd: ScriptedChatClient("always_walk", sd)
    assert run_many(good, range(3), out, model_name="m", retry_errors=True, log=lambda *_: None)["written"] == 3
    txt = report(out, with_baselines=False)
    assert "3 scored, 0 errored" in txt and "3 superseded" in txt


def test_api_key_never_written(tmp_path, stub_factory, monkeypatch, capsys):
    stub = stub_factory([(200, FORECAST, 0), (400, "ECHO_AUTH", 0)])
    monkeypatch.setenv("ONE_DEAL_API_KEY", SECRET)
    out = tmp_path / "k"
    rc = cli.main(["run", "--n", "2", "--seed", "0", "--out", str(out), "--model", "m", "--base-url", stub.url,
                   "--workers", "1", "--extra-body", '{"seed": 1}'])
    assert rc == 1  # errors happened
    assert all(r["auth"] == "Bearer " + SECRET for r in stub.requests)
    assert SECRET not in _files_text(out)
    printed = capsys.readouterr()
    assert SECRET not in printed.out + printed.err
    cfg = json.loads((out / "config.json").read_text())
    assert cfg["api_key_set"] is True and cfg["extra_body"] == {"seed": 1}
    assert "ECHO" not in _files_text(out) and "***" in _files_text(out)


def test_cli_scripted_run_and_report(tmp_path, capsys):
    out = tmp_path / "demo"
    assert cli.main(["run", "--scripted", "tone_reader", "--n", "12", "--seed", "0", "--out", str(out)]) == 0
    assert cli.main(["report", str(out), "--pass-at", "0.8"]) == 0
    text = capsys.readouterr().out
    for needle in ("mean", "deal rate", ">= 0.8", ">= 0.95", "<= 0", "deal instances", "optimistic",
                   "early close", "stall share", "tool calls per episode", "abandoned", ">=0.95 |",
                   "<0 |", "scripted baselines on the same 12 seeds", "oracle"):
        assert needle in text, needle


def test_cli_run_requires_settings(tmp_path, monkeypatch):
    for k in ("ONE_DEAL_BASE_URL", "ONE_DEAL_MODEL", "ONE_DEAL_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    assert cli.main(["run", "--n", "1", "--out", str(tmp_path / "x")]) == 2
    assert cli.main(["run", "--n", "1", "--out", str(tmp_path / "x"), "--model", "m",
                     "--base-url", "http://127.0.0.1:9", "--extra-body", "[1]"]) == 2


def test_report_counts_abandoned_on_no_deal_instances(tmp_path):
    sd = _no_deal_seed()
    out = tmp_path / "ab"
    run_many(ListClient([{"role": "assistant", "content": "hmm"}]), [sd], out, model_name="m", log=lambda *_: None)
    txt = report(out, with_baselines=False)
    assert "abandoned (score 0): 1 (text_only 1, tool_call_cap 0, context_full 0; 1 on no-deal instances" in txt
    assert "mean 0.000" in txt


def test_context_full_is_abandoned_not_error(tmp_path):
    """A client that cannot fit the conversation any more raises ContextFull: the episode is
    abandoned (score 0, also on a no-deal instance), not an excluded error."""
    class Full:
        def __init__(self):
            self.n = 0

        def complete(self, messages, tools):
            self.n += 1
            if self.n == 1:
                return _tools_msg(_call("get_status", {}))
            raise ContextFull("context full: prompt 16300 tokens")
    for sd in (3, _no_deal_seed()):
        rec = run_episode(Full(), sd)
        assert rec["status"] == "abandoned" and rec["abandon_reason"] == "context_full"
        assert rec["score"] == 0.0 and rec["outcome"] == "abandoned" and "context full" in rec["error"]
    out = tmp_path / "cf"
    run_many(lambda sd: Full(), [3, 4], out, model_name="m", log=lambda *_: None)
    txt = report(out, with_baselines=False)
    assert "2 scored, 0 errored" in txt and "context_full 2" in txt and "mean 0.000" in txt
