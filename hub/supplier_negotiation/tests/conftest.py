"""Shared helpers: a driver that plays tool calls through the real MCP server and state channel."""

from __future__ import annotations

import json
import types

import pytest
from mcp.server.mcpserver import MCPServer
from pydantic import TypeAdapter

import verifiers.v1 as vf
import verifiers.v1.mcp.server as mcp_server
from verifiers.v1.trace import Trace, TraceTask

from supplier_negotiation.state import NegotiationState
from supplier_negotiation.taskset import (SupplierData, SupplierNegotiationTaskset, SupplierTask,
                                          SupplierTasksetConfig)
from supplier_negotiation.toolset import SupplierToolset, SupplierToolsetConfig

ADAPTER = TypeAdapter(NegotiationState)


class Driver:
    """One rollout's tool server. The state lives as JSON between calls, pulled and pushed by the
    library's own `_pull_state` / `_push_state` (only the HTTP request is replaced)."""

    def __init__(self, monkeypatch, variant="one-deal", seed=0, styles=None, cap=None):
        self.blob = ADAPTER.dump_json(NegotiationState(variant=variant, seed=seed, styles=styles))
        self.toolset = SupplierToolset(SupplierToolsetConfig(max_tool_calls=cap))
        self.mcp = MCPServer("test")
        self.toolset.register(self.mcp)

        async def fake_request(method, url, secret, *, route=None, content=None, client=None):
            if method == "PUT":
                self.blob = content
            return types.SimpleNamespace(content=self.blob)

        monkeypatch.setattr(mcp_server, "_channel_request", fake_request)
        monkeypatch.setenv("VF_STATE_URL", "http://state.invalid/state")
        monkeypatch.setenv("VF_STATE_SECRET", "s")

    async def call(self, name, arguments=None) -> str:
        res = await self.mcp.call_tool(name, arguments if arguments is not None else {})
        assert len(res.content) == 1 and not res.is_error
        return res.content[0].text

    @property
    def state(self) -> NegotiationState:
        return ADAPTER.validate_json(self.blob)

    def restore(self, blob: bytes):
        self.blob = blob


@pytest.fixture
def driver(monkeypatch):
    def make(**kw):
        return Driver(monkeypatch, **kw)
    return make


def make_task(variant="one-deal", seed=0, styles=None, cap=None) -> SupplierTask:
    cfg = SupplierTasksetConfig(variant=variant, first_seed=seed, num_tasks=1, styles=styles,
                                max_tool_calls=cap)
    return next(iter(SupplierNegotiationTaskset(cfg)))


def make_trace(task: SupplierTask, state: NegotiationState) -> Trace:
    return Trace(task=TraceTask(type=type(task).__name__, data=task.data, key=task.key, hash=task.hash),
                 state=state,
                 agent=vf.AgentInfo(config=vf.AgentConfig(runtime=vf.SubprocessConfig()),
                                    name="test", trainable=False))


async def score_state(task: SupplierTask, state: NegotiationState) -> Trace:
    """Score a state through the task's real scoring path (metrics, then rewards)."""
    trace = make_trace(task, state)
    await task.score(trace)
    return trace
