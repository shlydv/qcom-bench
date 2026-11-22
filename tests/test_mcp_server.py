"""The one_deal MCP server, driven over real stdio by the official `mcp` client."""

import asyncio
import json
import os
import subprocess
import sys
import threading
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

pytest.importorskip("mcp")

from mcp.client.session import ClientSession  # noqa: E402
from mcp.client.stdio import StdioServerParameters, stdio_client  # noqa: E402

from one_deal.agent import _action_to_call, _RecordingEpisode  # noqa: E402
from one_deal.baselines import BASELINES  # noqa: E402
from one_deal.env import Episode  # noqa: E402
from one_deal.tools import TOOL_SPECS, call_tool  # noqa: E402

SERVER = Path(__file__).resolve().parents[1] / "mcp_server" / "one_deal_mcp.py"


@asynccontextmanager
async def server_session(seed, record):
    params = StdioServerParameters(command=sys.executable, args=[str(SERVER)],
                                   env={"ONE_DEAL_SEED": str(seed), "ONE_DEAL_RECORD": str(record)})
    with open(os.devnull, "w") as devnull:
        async with stdio_client(params, errlog=devnull) as (r, w):
            async with ClientSession(r, w) as s:
                init = await s.initialize()
                yield s, init


def _plan(policy, seed):
    return BASELINES[policy](_RecordingEpisode(seed)).actions


def test_lists_exactly_the_game_tools(tmp_path):
    async def go():
        async with server_session(0, tmp_path / "rec.json") as (s, init):
            listed = await s.list_tools()
            return init, listed
    init, listed = asyncio.run(go())
    assert init.server_info.name == "one_deal"
    caps = init.capabilities
    assert caps.tools is not None
    assert caps.resources is None and caps.prompts is None and caps.completions is None and caps.logging is None
    assert len(listed.tools) == 7
    want = [(t["function"]["name"], t["function"]["description"], t["function"]["parameters"]) for t in TOOL_SPECS]
    got = [(t.name, t.description, t.input_schema) for t in listed.tools]
    assert got == want
    assert listed.next_cursor is None


@pytest.mark.parametrize("policy", ["tone_reader", "ladder"])
def test_scripted_game_through_server_matches_step_action(tmp_path, policy):
    seeds = [0, 1, 2, 3, 4, 5]
    rec_path = tmp_path / "rec.json"
    seen_bad = []
    stop = threading.Event()

    def poll():  # the record must be valid JSON whenever anyone looks at it
        while not stop.is_set():
            if rec_path.exists():
                try:
                    json.loads(rec_path.read_text())
                except json.JSONDecodeError as e:
                    seen_bad.append(str(e))

    th = threading.Thread(target=poll, daemon=True)
    th.start()

    async def play(seed):
        shadow = Episode(seed)
        plan = _plan(policy, seed)
        async with server_session(seed, rec_path) as (s, _):
            first = json.loads(rec_path.read_text())
            assert first["seed"] == seed and first["calls"] == [] and first["talks_ended"] is False
            n = 0
            for i, (action, _info) in enumerate(plan):
                calls = ([("get_forecast", {})] if i == 0 else []) + [_action_to_call(action)]
                for name, args in calls:
                    res = await s.call_tool(name, args)
                    got = json.loads(res.content[0].text)
                    want = json.loads(json.dumps(call_tool(shadow, name, args)))
                    assert got == want
                    assert len(res.content) == 1 and res.structured_content is None
                    n += 1
                    rec = json.loads(rec_path.read_text())
                    assert rec["tool_calls_total"] == n and len(rec["calls"]) == n
                    assert rec["calls"][-1]["name"] == name and rec["calls"][-1]["result"] == got
        return json.loads(rec_path.read_text())

    try:
        for seed in seeds:
            rec = asyncio.run(play(seed))
            ref = BASELINES[policy](Episode(seed))
            assert rec["talks_ended"] is True
            assert rec["score"] == pytest.approx(ref.score(), abs=0)
            assert rec["final_terms"] == (ref.deal.as_dict() if ref.deal is not None else None)
            assert rec["outcome"] == ref.outcome
            assert rec["messages_used"] == ref.k
            assert rec["productive_exchanges"] == ref.brand.n
            assert rec["tool_errors"] == 0
    finally:
        stop.set()
        th.join(2)
    assert not seen_bad


def test_bad_calls_are_tool_errors_and_counted(tmp_path):
    rec_path = tmp_path / "rec.json"

    async def go():
        async with server_session(3, rec_path) as (s, _):
            out = []
            for name, args in [("propose_terms", {"wholesale_price": "1"}), ("get_status", {"x": 1}),
                               ("nope", {}), ("ask_brand", {"topic": "volume"})]:
                r = await s.call_tool(name, args)
                out.append(json.loads(r.content[0].text))
            return out
    out = asyncio.run(go())
    assert "error" in out[0] and "error" in out[1] and "error" in out[2]
    assert out[3]["result"] == "answered"
    rec = json.loads(rec_path.read_text())
    assert rec["tool_errors"] == 3
    assert rec["tool_calls"] == {"propose_terms": 1, "get_status": 1, "_unknown": 1, "ask_brand": 1}
    assert rec["messages_used"] == 1 and rec["score"] is None


@pytest.mark.parametrize("env,needle", [
    ({"ONE_DEAL_RECORD": "REC"}, "ONE_DEAL_SEED is not set"),
    ({"ONE_DEAL_SEED": "abc", "ONE_DEAL_RECORD": "REC"}, "is not an integer"),
    ({"ONE_DEAL_SEED": "1"}, "ONE_DEAL_RECORD is not set"),
    ({"ONE_DEAL_SEED": "1", "ONE_DEAL_RECORD": "MISSINGDIR"}, "does not exist"),
    ({"ONE_DEAL_SEED": "1", "ONE_DEAL_RECORD": "DIR"}, "not a regular file"),
])
def test_missing_or_bad_env_fails_fast(tmp_path, env, needle):
    subs = {"REC": str(tmp_path / "r.json"), "MISSINGDIR": str(tmp_path / "nope" / "r.json"), "DIR": str(tmp_path)}
    env = {k: subs.get(v, v) for k, v in env.items()}
    base = {k: v for k, v in os.environ.items() if not k.startswith("ONE_DEAL_")}
    p = subprocess.run([sys.executable, str(SERVER)], env={**base, **env}, input="", capture_output=True,
                       text=True, timeout=30)
    assert p.returncode == 2
    assert p.stdout == ""
    assert needle in p.stderr and "refusing to start" in p.stderr
    assert not (tmp_path / "r.json").exists()


def _hidden_strings(seed):
    s = Episode(seed).s
    vals = [s.A, s.V_B, s.U_R_star, s.S, s.ballpark_limit]
    out = set()
    for v in vals:
        if abs(v) >= 1000:
            out |= {f"{v:,.0f}", f"{round(v)}", repr(v)}
    out.add(repr(s.c))
    out.add(repr(s.holdback))
    return out


def test_no_hidden_number_in_listings_or_results(tmp_path):
    texts = []

    async def go(seed):
        async with server_session(seed, tmp_path / f"r{seed}.json") as (s, _):
            listed = await s.list_tools()
            texts.append(json.dumps([t.model_dump(mode="json") for t in listed.tools]))
            plan = _plan("tone_reader", seed)
            for i, (action, _info) in enumerate(plan):
                calls = ([("get_forecast", {}), ("get_status", {})] if i == 0 else []) + [_action_to_call(action)]
                for name, args in calls:
                    r = await s.call_tool(name, args)
                    texts.append(r.content[0].text)
            r = await s.call_tool("profit_calculator", {"wholesale_price": 1.0, "listing_fee": 0, "revenue_share": 0})
            texts.append(r.content[0].text)

    for seed in (0, 7, 11):
        texts.clear()
        asyncio.run(go(seed))
        blob = "\n".join(texts)
        assert '"score"' not in blob
        for h in _hidden_strings(seed):
            assert h not in blob, (seed, h)
