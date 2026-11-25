"""The tool server: exactly `one_deal.tools.TOOL_SPECS`, every call delegated to `call_tool`.

Why the tools are registered from `TOOL_SPECS` rather than written as typed `@vf.tool` methods:
the MCP server validates a call's arguments against the function signature before the body runs,
so a string where a number belongs, a missing argument or an extra one would be rejected by the
library with its own message, and the model would see a different error from the one the
existing runner gives it. Here a tool is registered with the exact JSON schema from `TOOL_SPECS`
and receives the raw arguments, so `call_tool` makes every decision (and writes every error
message), and the result text is the same `json.dumps(result)` the existing runner puts in its
tool message.

This uses `MCPServer._tool_manager` (private API of the `mcp` package, 2.2.x installed with
verifiers 0.4.1); tests/test_schema.py and tests/test_wire.py drive the real `MCPServer`, so a
change there fails loudly.

No `from __future__ import annotations` here: the library resolves the handlers' annotations
from the wrapper's module, where `Optional` would not exist.
"""

import copy
import json
from typing import Any, Optional

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.tools.base import Tool
from mcp_types import CallToolResult, TextContent
from pydantic import Field

import verifiers.v1 as vf

from supplier_negotiation._core import ensure_core
from supplier_negotiation.state import NegotiationState, RecordedCall, max_tool_calls, replay

ensure_core()

from one_deal.tools import TOOL_SPECS, call_tool  # noqa: E402


class SupplierToolsetConfig(vf.ToolsetConfig):
    max_tool_calls: Optional[int] = Field(None, ge=1)
    """Calls the toolset runs per game. A call past it returns an error and is not played, so
    the game stays unfinished. None = the existing runner's default for the variant (40)."""


class _RawTool(Tool):
    """A tool that hands its raw argument dict to its function and returns its text unchanged."""

    async def run(self, arguments, context, convert_result: bool = False):
        text = await self.fn(arguments)
        return CallToolResult(content=[TextContent(text=text)])


class SupplierToolset(vf.Toolset[SupplierToolsetConfig, NegotiationState]):
    TOOL_PREFIX = None  # bare names: get_forecast, propose_terms, ... as in TOOL_SPECS

    def register(self, mcp: MCPServer) -> None:
        for spec in TOOL_SPECS:
            fn = spec["function"]
            name = fn["name"]
            tool = _RawTool.from_function(
                self._with_state(self._handler(name)),
                name=name,
                description=fn["description"],
                structured_output=False,
            )
            tool.parameters = copy.deepcopy(fn["parameters"])
            mcp._tool_manager._tools[name] = tool

    def _handler(self, name: str):
        async def call(arguments: Optional[dict[str, Any]] = None) -> str:
            return self.run_call(name, arguments)

        return call

    def run_call(self, name: str, arguments: Optional[dict[str, Any]]) -> str:
        """Play one call against `self.state` and return the result text."""
        state = self.state
        cap = max_tool_calls(self.config.max_tool_calls, state.variant)
        if len(state.calls) >= cap:
            return json.dumps({"error": f"{name}: the tool-call limit of {cap} calls is reached; "
                                        f"no further calls are played and the talks stay unfinished."})
        ep = replay(state)  # the calls so far; this one is played on top and then recorded
        result = call_tool(ep, name, arguments)
        state.calls.append(RecordedCall(name=name, arguments=arguments))
        return json.dumps(result)


if __name__ == "__main__":
    SupplierToolset.run()
