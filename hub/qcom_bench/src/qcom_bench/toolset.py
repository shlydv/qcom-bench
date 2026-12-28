"""Dynamic MCP toolset serving any of the 6 QCom-Bench v2 variants."""

import copy
import json
from typing import Any, Optional

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.tools.base import Tool
from mcp_types import CallToolResult, TextContent
from pydantic import Field

import verifiers.v1 as vf

from qcom_bench.state import QComState, RecordedCall, env_bundle, max_tool_calls, replay


class QComToolsetConfig(vf.ToolsetConfig):
    variant: str = "demand"
    max_tool_calls: Optional[int] = Field(None, ge=1)


class _RawTool(Tool):
    async def run(self, arguments, context, convert_result: bool = False):
        text = await self.fn(arguments)
        return CallToolResult(content=[TextContent(text=text)])


class QComToolset(vf.Toolset[QComToolsetConfig, QComState]):
    TOOL_PREFIX = None

    def register(self, mcp: MCPServer) -> None:
        specs, _, _ = env_bundle(self.config.variant)
        for spec in specs:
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
        state = self.state
        cap = max_tool_calls(self.config.max_tool_calls, state.variant)
        if len(state.calls) >= cap:
            return json.dumps({"error": f"{name}: tool-call limit {cap} reached"})
        ep = replay(state)
        _, call_fn, dumps_fn = env_bundle(state.variant)
        result = call_fn(ep, name, arguments or {})
        state.calls.append(RecordedCall(name=name, arguments=arguments))
        return dumps_fn(result)


if __name__ == "__main__":
    QComToolset.run()
