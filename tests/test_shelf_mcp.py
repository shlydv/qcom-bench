"""The one_deal MCP server in shelf mode (ONE_DEAL_ENV=shelf), over real stdio."""

import asyncio
import json
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

pytest.importorskip("mcp")

from mcp.client.session import ClientSession  # noqa: E402
from mcp.client.stdio import StdioServerParameters, stdio_client  # noqa: E402

from one_deal.agent import ScriptedChatClient  # noqa: E402
from one_deal.shelf.baselines import SHELF_BASELINES  # noqa: E402
from one_deal.shelf.env import ShelfEpisode  # noqa: E402
from one_deal.shelf.tools import TOOL_SPECS, call_tool  # noqa: E402

SERVER = Path(__file__).resolve().parents[1] / "mcp_server" / "one_deal_mcp.py"


@asynccontextmanager
async def server_session(seed, record, env="shelf"):
    e = {"ONE_DEAL_SEED": str(seed), "ONE_DEAL_RECORD": str(record)}
    if env is not None:
        e["ONE_DEAL_ENV"] = env
    params = StdioServerParameters(command=sys.executable, args=[str(SERVER)], env=e)
    with open(os.devnull, "w") as devnull:
        async with stdio_client(params, errlog=devnull) as (r, w):
            async with ClientSession(r, w) as s:
                init = await s.initialize()
                yield s, init


def test_lists_exactly_the_shelf_tools_under_the_same_server_name(tmp_path):
    async def go():
        async with server_session(0, tmp_path / "rec.json") as (s, init):
            return init, await s.list_tools()
    init, listed = asyncio.run(go())
    assert init.server_info.name == "one_deal"
    assert init.capabilities.resources is None and init.capabilities.prompts is None
    want = [(t["function"]["name"], t["function"]["description"], t["function"]["parameters"]) for t in TOOL_SPECS]
    assert [(t.name, t.description, t.input_schema) for t in listed.tools] == want
    assert len(listed.tools) == 8


@pytest.mark.parametrize("policy", ["explore_narrow", "haggle_even"])
def test_scripted_shelf_game_through_server(tmp_path, policy):
    async def play(seed, rec_path):
        shadow = ShelfEpisode(seed)
        async with server_session(seed, rec_path) as (s, _):
            first = json.loads(rec_path.read_text())
            assert first["env"] == "shelf" and first["calls"] == [] and first["shelf_closed"] is False
            for calls, _info in ScriptedChatClient(policy, seed, env="shelf").steps:
                for name, args in calls:
                    res = await s.call_tool(name, args)
                    text = res.content[0].text
                    assert text.startswith('{"') and '": ' not in text  # compact separators
                    assert json.loads(text) == json.loads(json.dumps(call_tool(shadow, name, args)))
        return json.loads(rec_path.read_text())

    for seed in (0, 1, 2):
        rec = asyncio.run(play(seed, tmp_path / f"r{seed}.json"))
        ref = SHELF_BASELINES[policy](ShelfEpisode(seed)).result()
        assert rec["shelf_closed"] is True and rec["score"] == ref["score"]
        assert rec["messages_used"] == ref["messages_used"] and rec["end_reason"] == ref["end_reason"]
        assert rec["tool_errors"] == 0 and len(rec["calls"]) == rec["tool_calls_total"]


def test_bad_calls_are_tool_errors(tmp_path):
    rec_path = tmp_path / "rec.json"

    async def go():
        async with server_session(3, rec_path) as (s, _):
            out = []
            for name, args in [("accept_offer", {}), ("walk_away", {}), ("get_status", {}),
                               ("ask_brand", {"product": "P1", "topic": "volume"})]:
                out.append(json.loads((await s.call_tool(name, args)).content[0].text))
            return out
    out = asyncio.run(go())
    assert all("error" in o for o in out[:3]) and out[3]["result"] == "answered"
    rec = json.loads(rec_path.read_text())
    assert rec["tool_errors"] == 3 and rec["messages_used"] == 1 and rec["score"] is None


def test_default_env_is_one_deal_and_bad_env_refused(tmp_path):
    async def go():
        async with server_session(0, tmp_path / "rec.json", env=None) as (s, _):
            return await s.list_tools()
    assert len(asyncio.run(go()).tools) == 7
    base = {k: v for k, v in os.environ.items() if not k.startswith("ONE_DEAL_")}
    p = subprocess.run([sys.executable, str(SERVER)], input="", capture_output=True, text=True, timeout=30,
                       env={**base, "ONE_DEAL_SEED": "1", "ONE_DEAL_RECORD": str(tmp_path / "r.json"),
                            "ONE_DEAL_ENV": "shelves"})
    assert p.returncode == 2 and "ONE_DEAL_ENV" in p.stderr and "refusing to start" in p.stderr
    assert not (tmp_path / "r.json").exists()
