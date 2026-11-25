"""End to end on a real tool-server process: the toolset launched the way verifiers launches it
(`python -m supplier_negotiation.toolset`, config in VF_CONFIG, state over HTTP), a stand-in for
the interception server's /state and /task endpoints, and the MCP client the `null` harness uses.
No model, no network beyond loopback."""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from verifiers.v1.harnesses.utils.mcp import mcp_client, mcp_content_to_chat_content

import supplier_negotiation.gold as gold
from one_deal.agent import ScriptedChatClient, run_episode
from one_deal.tools import TOOL_SPECS
from supplier_negotiation.state import NegotiationState
from supplier_negotiation.toolset import SupplierToolsetConfig

from conftest import ADAPTER, make_task, score_state

SECRET = "test-secret"
SRC = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).resolve().parents[3] / "src")]


class StateChannel:
    """Serves GET/PUT /state and GET /task for one rollout, like the interception server."""

    def __init__(self, state: NegotiationState, task):
        self.blob = ADAPTER.dump_json(state)
        self.task_json = {"cls": "supplier_negotiation.taskset:SupplierData", "task": task.data.model_dump_json()}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _ok(self, body: bytes):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _auth(self) -> bool:
                if self.headers.get("Authorization") != f"Bearer {SECRET}":
                    self.send_response(401)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return False
                return True

            def do_GET(self):
                if not self._auth():
                    return
                self._ok(outer.blob if self.path.endswith("/state") else json.dumps(outer.task_json).encode())

            def do_PUT(self):
                if not self._auth():
                    return
                outer.blob = self.rfile.read(int(self.headers["Content-Length"]))
                self._ok(outer.blob)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/state"

    @property
    def state(self) -> NegotiationState:
        return ADAPTER.validate_json(self.blob)

    def close(self):
        self.server.shutdown()


class ToolServer:
    def __init__(self, tmp_path, channel: StateChannel, cap=None):
        workdir = Path(tempfile.mkdtemp(dir=tmp_path))   # one port file per server
        port_file = workdir / "port"
        env = {**os.environ,
               "PYTHONPATH": os.pathsep.join(SRC),
               "PYTHONDONTWRITEBYTECODE": "1",
               "VF_CONFIG": SupplierToolsetConfig(max_tool_calls=cap).model_dump_json(),
               "VF_STATE_URL": channel.url, "VF_STATE_SECRET": SECRET,
               "MCP_PORT_FILE": str(port_file)}
        self.proc = subprocess.Popen([sys.executable, "-m", "supplier_negotiation.toolset"], env=env,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        deadline = time.monotonic() + 60
        while not (port_file.exists() and port_file.read_text().isdigit()):
            if self.proc.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError(f"tool server did not start: {self.proc.stderr.read().decode()[-2000:]}")
            time.sleep(0.1)
        self.url = f"http://127.0.0.1:{port_file.read_text()}/mcp"

    def close(self):
        self.proc.terminate()
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()


@pytest.fixture
def served(tmp_path):
    made = []

    def make(variant="one-deal", seed=0, cap=None):
        ch = StateChannel(NegotiationState(variant=variant, seed=seed), make_task(variant, seed, cap=cap))
        srv = ToolServer(tmp_path, ch, cap)
        made.extend([srv, ch])
        return srv, ch

    yield make
    for x in made:
        x.close()


async def test_listing_and_a_scripted_game_over_the_wire(served):
    for variant, player in (("one-deal", "ladder"), ("styles", "style_oracle")):
        seed = 11
        srv, ch = served(variant, seed)
        rec = run_episode(ScriptedChatClient(player, seed, env=variant), seed, env=variant)
        async with mcp_client({"url": srv.url}) as client:
            listed = (await client.list_tools()).tools
            # what the null harness builds the model's tool list from
            assert [(t.name, t.description, t.input_schema) for t in listed] == \
                [(s["function"]["name"], s["function"]["description"], s["function"]["parameters"])
                 for s in TOOL_SPECS]
            for m in rec["messages"]:
                for tc in m.get("tool_calls") or []:
                    res = await client.call_tool(tc["function"]["name"], json.loads(tc["function"]["arguments"]))
                    seen = mcp_content_to_chat_content(res.content)  # exactly what the model is shown
                    want = next(x["content"] for x in rec["messages"]
                                if x["role"] == "tool" and x["tool_call_id"] == tc["id"])
                    assert seen == want
        trace = await score_state(make_task(variant, seed), ch.state)   # state as pushed over HTTP
        assert trace.reward == rec["score"]
        assert ch.state.seed == seed and len(ch.state.calls) == rec["tool_calls_total"]


async def test_bad_arguments_and_the_cap_over_the_wire(served):
    srv, ch = served("one-deal", 1, cap=3)
    async with mcp_client({"url": srv.url}) as client:
        r = await client.call_tool("propose_terms", {"wholesale_price": "9", "listing_fee": 0, "revenue_share": 0})
        assert not r.is_error and "must be a JSON number" in json.loads(mcp_content_to_chat_content(r.content))["error"]
        r = await client.call_tool("get_status", {"x": 1})
        assert "unexpected argument" in json.loads(mcp_content_to_chat_content(r.content))["error"]
        await client.call_tool("get_status", {})
        r = await client.call_tool("accept_offer", {})            # the 4th call, past a cap of 3
        assert "tool-call limit of 3" in json.loads(mcp_content_to_chat_content(r.content))["error"]
    assert len(ch.state.calls) == 3
    trace = await score_state(make_task("one-deal", 1, cap=3), ch.state)
    assert trace.reward == 0.0 and trace.metrics["abandoned"] == 1.0
