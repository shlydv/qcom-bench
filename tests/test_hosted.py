"""Hosted-model support (DeepSeek-style thinking APIs): reasoning pass-back, per-call usage and
episode totals, cost in the report, the host-based max_tokens default. Stub servers bind to
127.0.0.1 only; nothing here touches the network."""

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from one_deal import cli
from one_deal.agent import ApiError, HttpChatClient, run_episode
from one_deal.runs import load_records, report, run_many

SECRET = "sk-test-SENTINEL-4d1e88"

U1 = {"prompt_tokens": 1000, "completion_tokens": 300, "total_tokens": 1300, "prompt_cache_hit_tokens": 600,
      "prompt_cache_miss_tokens": 400, "completion_tokens_details": {"reasoning_tokens": 250}}
U2 = {"prompt_tokens": 1500, "completion_tokens": 200, "total_tokens": 1700, "prompt_cache_hit_tokens": 1000,
      "prompt_cache_miss_tokens": 500, "completion_tokens_details": {"reasoning_tokens": 150}}
PLAIN = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}


def _call(name, args, cid):
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def _msg(name, cid, reasoning):
    return {"role": "assistant", "content": "", "reasoning_content": reasoning,
            "tool_calls": [_call(name, {}, cid)]}


def _completion(msg, usage):
    d = {"choices": [{"index": 0, "message": msg, "finish_reason": "tool_calls"}]}
    if usage is not None:
        d["usage"] = usage
    return d


class ThinkingStub:
    """Answers turn n of a conversation (n = number of assistant turns already in the request) with
    get_forecast then walk_away, each with its own reasoning_content. strict=True mimics DeepSeek
    thinking mode with tools: HTTP 400 if any earlier assistant turn lacks reasoning_content."""

    def __init__(self, usages=(U1, U2), strict=False):
        self.requests = []
        self.lock = threading.Lock()
        stub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                with stub.lock:
                    stub.requests.append(body)
                prior = [m for m in body["messages"] if m["role"] == "assistant"]
                if strict and body.get("tools") and any("reasoning_content" not in m for m in prior):
                    status, resp = 400, {"error": {"message": "reasoning_content must be passed back"}}
                else:
                    n = len(prior)
                    name = "get_forecast" if n == 0 else "walk_away"
                    status, resp = 200, _completion(_msg(name, f"c{n}", f"think-{n}"), usages[min(n, len(usages) - 1)])
                data = json.dumps(resp).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def stubs():
    made = []

    def make(**kw):
        s = ThinkingStub(**kw)
        made.append(s)
        return s
    yield make
    for s in made:
        s.close()


def _client(stub, **kw):
    return HttpChatClient(stub.url, "deepseek-test", SECRET, timeout=5, backoff_base=0.001, **kw)


# ------------------------------------------------------------------ pass-back

def test_default_passes_reasoning_back_and_transcript_unchanged(stubs):
    a, b = stubs(), stubs()
    rec_on = run_episode(_client(a), 5)
    rec_off = run_episode(_client(b, passthrough_keys=()), 5)
    assert rec_on["status"] == rec_off["status"] == "done"
    sent_on = a.requests[1]["messages"][2]
    sent_off = b.requests[1]["messages"][2]
    assert sent_on["role"] == "assistant" and sent_on["reasoning_content"] == "think-0"
    assert "reasoning_content" not in sent_off
    # non-assistant messages never get it; first request has nothing to pass back
    assert all("reasoning_content" not in m for m in a.requests[1]["messages"] if m["role"] != "assistant")
    # the stored transcript is the same either way and keeps the reasoning
    assert rec_on["messages"] == rec_off["messages"]
    assert rec_on["messages"][2]["reasoning_content"] == "think-0"


def test_non_string_passthrough_values_are_not_sent():
    from one_deal.agent import _wire
    m = {"role": "assistant", "content": "x", "reasoning_content": {"not": "a string"}, "other": "y"}
    assert _wire(m, ("reasoning_content", "other")) == {"role": "assistant", "content": "x", "other": "y"}
    assert _wire({"role": "user", "content": "u", "other": "y"}, ("other",)) == {"role": "user", "content": "u"}
    with pytest.raises(TypeError):
        HttpChatClient("http://127.0.0.1:9", "m", passthrough_keys="reasoning_content")


def test_strict_stub_default_finishes_no_pass_back_errors(stubs):
    s1, s2 = stubs(strict=True), stubs(strict=True)
    ok = run_episode(_client(s1), 5)
    bad = run_episode(_client(s2, passthrough_keys=()), 5)
    assert ok["status"] == "done" and ok["outcome"] == "no_deal" and ok["model_turns"] == 2
    assert bad["status"] == "error" and bad["score"] is None and "HTTP 400" in bad["error"]
    assert len(s2.requests) == 2  # 400 is not retried
    # tokens of the call that did answer are still recorded on the errored episode
    assert bad["usage_calls"] == [U1] and bad["usage_totals"]["prompt_tokens"] == 1000


def test_cli_pass_back_flags(tmp_path, stubs, monkeypatch, capsys):
    monkeypatch.setenv("ONE_DEAL_API_KEY", SECRET)
    s_def, s_none, s_two = stubs(), stubs(), stubs()
    base = ["run", "--n", "1", "--seed", "5", "--model", "m", "--workers", "1"]
    assert cli.main(base + ["--out", str(tmp_path / "a"), "--base-url", s_def.url]) == 0
    assert cli.main(base + ["--out", str(tmp_path / "b"), "--base-url", s_none.url, "--no-pass-back"]) == 0
    assert cli.main(base + ["--out", str(tmp_path / "c"), "--base-url", s_two.url,
                            "--pass-back", "reasoning_content", "--pass-back", "reasoning"]) == 0
    cfg = lambda d: json.loads((tmp_path / d / "config.json").read_text())
    assert cfg("a")["pass_back"] == ["reasoning_content"]
    assert cfg("b")["pass_back"] == []
    assert cfg("c")["pass_back"] == ["reasoning_content", "reasoning"]
    assert s_def.requests[1]["messages"][2]["reasoning_content"] == "think-0"
    assert "reasoning_content" not in s_none.requests[1]["messages"][2]
    assert s_two.requests[1]["messages"][2]["reasoning_content"] == "think-0"
    assert load_records(tmp_path / "a")[0]["messages"] == load_records(tmp_path / "b")[0]["messages"]
    out = capsys.readouterr().out
    assert "pass back on assistant turns: reasoning_content" in out and "pass back on assistant turns: none" in out
    with pytest.raises(SystemExit):
        cli.main(base + ["--out", str(tmp_path / "d"), "--base-url", s_def.url, "--no-pass-back",
                         "--pass-back", "x"])


# ------------------------------------------------------------------ usage

def test_usage_totals_with_cache_fields(stubs):
    rec = run_episode(_client(stubs()), 5)
    assert rec["usage_calls"] == [U1, U2]  # exactly as returned
    t = rec["usage_totals"]
    assert t["model_calls"] == 2 and t["calls_with_usage"] == 2
    assert (t["prompt_tokens"], t["prompt_cache_hit_tokens"], t["prompt_cache_miss_tokens"]) == (2500, 1600, 900)
    assert (t["completion_tokens"], t["reasoning_tokens"], t["calls_with_reasoning_tokens"]) == (500, 400, 2)
    assert t["calls_without_cache_split"] == 0
    # the old summed field is unchanged in shape
    assert rec["usage"] == {"prompt_tokens": 2500, "completion_tokens": 500, "total_tokens": 3000}


def test_usage_totals_without_cache_fields(stubs):
    rec = run_episode(_client(stubs(usages=(PLAIN,))), 5)
    t = rec["usage_totals"]
    assert rec["usage_calls"] == [PLAIN, PLAIN]
    assert (t["prompt_tokens"], t["prompt_cache_hit_tokens"], t["prompt_cache_miss_tokens"]) == (200, 0, 200)
    assert t["calls_without_cache_split"] == 2 and t["calls_with_reasoning_tokens"] == 0


def test_usage_missing_and_partial_split():
    from one_deal.agent import add_usage, new_usage_totals
    t = new_usage_totals()
    add_usage(t, None)
    add_usage(t, {"prompt_tokens": 50, "completion_tokens": 5, "prompt_cache_hit_tokens": 20})
    add_usage(t, {"prompt_tokens": 30, "completion_tokens": 5, "prompt_cache_miss_tokens": 10})
    assert t["model_calls"] == 3 and t["calls_with_usage"] == 2
    assert (t["prompt_cache_hit_tokens"], t["prompt_cache_miss_tokens"]) == (40, 40)


# ------------------------------------------------------------------ report: tokens and cost

class UsageClient:
    """get_forecast then walk_away with usages U1, U2; or, if fail, one answered call then an API 400."""

    def __init__(self, fail=False):
        self.n = 0
        self.fail = fail

    def complete(self, messages, tools):
        self.n += 1
        if self.n == 1:
            return {**_msg("get_forecast", "c0", "t0"), "usage": U1}
        if self.fail:
            raise ApiError("HTTP 400 from stub", 400, False)
        return {**_msg("walk_away", "c1", "t1"), "usage": U2}


def _num(pattern, text):
    m = re.search(pattern, text)
    assert m, pattern
    return float(m.group(1).replace(",", ""))


def _usage_run(tmp_path):
    out = tmp_path / "u"
    run_many(lambda sd: UsageClient(fail=(sd == 3)), range(4), out, model_name="m", log=lambda *_: None)
    return out


def test_report_token_lines_hand_computed(tmp_path):
    out = _usage_run(tmp_path)
    txt = report(out, with_baselines=False)
    # 3 done episodes x (U1 + U2) + 1 errored episode x U1:
    # calls 3*2+1 = 7; prompt 3*2500+1000 = 8500; hit 3*1600+600 = 5400; miss 3*900+400 = 3100;
    # completion 3*500+300 = 1800; reasoning 3*400+250 = 1450; per episode (n=4) divide by 4
    assert "3 scored, 1 errored" in txt
    assert "tokens over all 4 episode lines in the file (1 errored, 0 superseded" in txt
    assert ("total:            model calls 7  prompt 8,500  cache hit 5,400  cache miss 3,100  "
            "completion 1,800  reasoning 1,450") in txt
    assert ("mean per episode: model calls 1.8  prompt 2,125.0  cache hit 1,350.0  cache miss 775.0  "
            "completion 450.0  reasoning 362.5") in txt
    assert "cost: no prices given" in txt
    assert "did not report cache hits/misses" not in txt


def test_report_cost_lines_hand_computed(tmp_path, capsys):
    out = _usage_run(tmp_path)
    assert cli.main(["report", str(out), "--no-baselines", "--price-in-miss", "2", "--price-in-hit", "0.5",
                     "--price-out", "10"]) == 0
    txt = capsys.readouterr().out
    # miss 3100*2/1e6 = 0.0062; hit 5400*0.5/1e6 = 0.0027; out 1800*10/1e6 = 0.018
    # total 0.0269; per episode 0.0269/4 = 0.006725; 100 episodes 0.6725
    assert "cost at $2 / 1M input cache-miss, $0.5 / 1M input cache-hit, $10 / 1M output" in txt
    assert _num(r"total \$([\d.,]+) \(input miss", txt) == pytest.approx(0.0269, abs=1e-4)
    assert _num(r"input miss \$([\d.,]+)", txt) == pytest.approx(0.0062, abs=1e-4)
    assert _num(r"input hit \$([\d.,]+)", txt) == pytest.approx(0.0027, abs=1e-4)
    assert _num(r"output \$([\d.,]+)\)", txt) == pytest.approx(0.018, abs=1e-4)
    assert _num(r"mean per episode \$([\d.,]+)", txt) == pytest.approx(0.006725, abs=1e-4)
    assert _num(r"projected for 100 episodes \$([\d.,]+)", txt) == pytest.approx(0.6725, abs=0.006)
    assert "errored episodes' tokens count toward cost but not toward any score statistic" in txt


def test_report_cost_partial_prices_and_no_cache_split(tmp_path, stubs):
    out = tmp_path / "p"
    run_many(_client(stubs(usages=(PLAIN,))), range(2), out, model_name="m", log=lambda *_: None)
    txt = report(out, with_baselines=False, price_in_miss=1.0)
    # 2 episodes x 2 calls x 100 prompt = 400 tokens, all misses: 400 * 1 / 1e6 = 0.0004
    assert "4 of 4 calls with usage did not report cache hits/misses" in txt
    assert "reasoning not reported" in txt
    assert "hits priced at the miss price $1" in txt and "output price not given: counted as $0" in txt
    assert _num(r"total \$([\d.,]+) \(input miss", txt) == pytest.approx(0.0004, abs=1e-5)


def test_report_old_records_fall_back_to_usage(tmp_path):
    out = tmp_path / "old"
    out.mkdir()
    rec = {"seed": 1, "status": "error", "score": None, "model": "m", "model_turns": 3,
           "usage": {"prompt_tokens": 900, "completion_tokens": 90, "total_tokens": 990}}
    (out / "episodes.jsonl").write_text(json.dumps(rec) + "\n")
    txt = report(out, with_baselines=False, price_out=1.0)
    assert "model calls 3  prompt 900  cache hit 0  cache miss 900  completion 90" in txt
    assert "no scored episodes" in txt and "cost at" in txt


# ------------------------------------------------------------------ max_tokens default

def test_default_max_tokens_by_host():
    assert cli.default_max_tokens("https://api.deepseek.com") == 8192
    assert cli.default_max_tokens("https://API.DeepSeek.com/v1/") == 8192
    assert cli.default_max_tokens("http://127.0.0.1:8000/v1") == 2048
    assert cli.default_max_tokens("https://api.deepseek.com.example.org") == 2048
    assert cli.default_max_tokens(None) == 2048


def test_cli_deepseek_max_tokens_default_and_flag(tmp_path, monkeypatch, capsys):
    """deadline 0: config is written and the settings printed, but no episode starts, so nothing
    is sent to the (real) host."""
    monkeypatch.setenv("ONE_DEAL_API_KEY", SECRET)
    base = ["run", "--n", "1", "--model", "deepseek-flash", "--base-url", "https://api.deepseek.com",
            "--deadline-minutes", "0"]
    assert cli.main(base + ["--out", str(tmp_path / "a")]) == 0
    assert cli.main(base + ["--out", str(tmp_path / "b"), "--max-tokens", "1000"]) == 0
    out = capsys.readouterr().out
    assert "max_tokens: 8192 (default for this host)" in out and "max_tokens: 1000 (flag)" in out
    assert SECRET not in out
    a = json.loads((tmp_path / "a" / "config.json").read_text())
    b = json.loads((tmp_path / "b" / "config.json").read_text())
    assert (a["max_tokens"], a["max_tokens_source"]) == (8192, "default")
    assert (b["max_tokens"], b["max_tokens_source"]) == (1000, "flag")
    assert not (tmp_path / "a" / "episodes.jsonl").exists() or load_records(tmp_path / "a") == []


def test_cli_other_host_keeps_old_default(tmp_path, stubs, monkeypatch):
    monkeypatch.setenv("ONE_DEAL_API_KEY", SECRET)
    s = stubs()
    assert cli.main(["run", "--n", "1", "--seed", "5", "--model", "m", "--base-url", s.url,
                     "--out", str(tmp_path / "o")]) == 0
    assert s.requests[0]["max_tokens"] == 2048


# ------------------------------------------------------------------ key never written

def test_api_key_never_written_or_printed(tmp_path, stubs, monkeypatch, capsys):
    monkeypatch.setenv("ONE_DEAL_API_KEY", SECRET)
    s = stubs(strict=True)
    out = tmp_path / "k"
    rc = cli.main(["run", "--n", "2", "--seed", "0", "--out", str(out), "--model", "m", "--base-url", s.url,
                   "--workers", "1"])
    assert rc == 0
    rc = cli.main(["run", "--n", "3", "--seed", "0", "--out", str(out), "--model", "m", "--base-url", s.url,
                   "--workers", "1", "--no-pass-back"])
    assert rc == 1  # the new seed errors with 400
    assert cli.main(["report", str(out), "--price-in-miss", "0.3", "--price-in-hit", "0.03",
                     "--price-out", "1.2"]) == 0
    files = "\n".join(p.read_text() for p in Path(out).rglob("*") if p.is_file())
    printed = capsys.readouterr()
    assert SECRET not in files and SECRET not in printed.out + printed.err
    assert "projected for 100 episodes" in printed.out
