"""MCP server (stdio) that exposes one one-deal episode through exactly the 7 game tools, or (with
ONE_DEAL_ENV=shelf) one shelf episode through exactly the 8 shelf tools, or (with ONE_DEAL_ENV=season)
one season through exactly the 13 season tools.

Used by scripts/run_claude_headless.py so that a Claude Code agent with no built-in tools can
play the game and nothing else. Needs the official `mcp` Python SDK (not a dependency of the
`one_deal` package, which stays standard-library only).

Environment (the first two are required; the server refuses to start without them):
  ONE_DEAL_SEED    integer seed of the episode
  ONE_DEAL_RECORD  path of the JSON record file; rewritten atomically after every tool call
  ONE_DEAL_ENV     "one-deal" (default when unset), "shelf", "styles" (one-deal's 7 tools on a
                   brand with a hidden negotiation style) or "season" (the 13 season tools)
  ONE_DEAL_STYLES  (styles only, optional) comma-separated styles to draw from, default all five

Exposes tools only: no resources, no prompts. Tool names, descriptions and input schemas are
exactly `one_deal.tools.TOOL_SPECS` (shelf: `one_deal.shelf.tools.TOOL_SPECS`); every call goes
through that module's `call_tool` on one `Episode` (`ShelfEpisode`), and the result is the same
dict the HTTP runner sends back, as JSON text (compact separators for the shelf, as in the HTTP
runner). The server name is `one_deal` in both modes, so `mcp__one_deal__*` covers both. Nothing
but protocol messages is written to stdout (the SDK points fd 1 at stderr while serving).
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from one_deal.env import Episode, score_deal  # noqa: E402
from one_deal.tools import TOOL_SPECS, call_tool  # noqa: E402

SERVER_NAME = "one_deal"
ENV_SEED = "ONE_DEAL_SEED"
ENV_RECORD = "ONE_DEAL_RECORD"
ENV_ENV = "ONE_DEAL_ENV"
ENV_STYLES = "ONE_DEAL_STYLES"
ENVS = ("one-deal", "shelf", "styles", "season", "demand", "warehouse")


class ConfigError(ValueError):
    pass


def read_env(environ=None) -> str:
    """The environment to serve (ONE_DEAL_ENV, default one-deal), or ConfigError."""
    environ = os.environ if environ is None else environ
    raw = environ.get(ENV_ENV)
    if raw is None or raw.strip() == "":
        return "one-deal"
    if raw.strip() not in ENVS:
        raise ConfigError(f"{ENV_ENV}={raw!r} is not one of {', '.join(ENVS)}.")
    return raw.strip()


def read_styles(environ=None):
    """The style filter (ONE_DEAL_STYLES) as a canonical tuple, None for all five, or ConfigError."""
    environ = os.environ if environ is None else environ
    raw = environ.get(ENV_STYLES)
    if raw is None or raw.strip() == "":
        return None
    from one_deal.styles.scenario import StylesError, parse_styles
    try:
        return parse_styles(raw)
    except StylesError as e:
        raise ConfigError(f"{ENV_STYLES}={raw!r}: {e}.") from None


def read_config(environ=None):
    """(seed, record_path) from the environment, or ConfigError with a readable message."""
    environ = os.environ if environ is None else environ
    raw_seed = environ.get(ENV_SEED)
    if raw_seed is None or raw_seed.strip() == "":
        raise ConfigError(f"{ENV_SEED} is not set; it must be the integer seed of the episode.")
    try:
        seed = int(raw_seed.strip())
    except ValueError:
        raise ConfigError(f"{ENV_SEED}={raw_seed!r} is not an integer.") from None
    raw_rec = environ.get(ENV_RECORD)
    if raw_rec is None or raw_rec.strip() == "":
        raise ConfigError(f"{ENV_RECORD} is not set; it must be the path of the record file to write.")
    rec = Path(raw_rec).expanduser()
    if not rec.parent.is_dir():
        raise ConfigError(f"{ENV_RECORD}={raw_rec!r}: directory {str(rec.parent)!r} does not exist.")
    if rec.exists() and not rec.is_file():
        raise ConfigError(f"{ENV_RECORD}={raw_rec!r} exists and is not a regular file.")
    return seed, rec


def write_atomic(path: Path, text: str):
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def env_tools(env: str):
    """(TOOL_SPECS, call_tool) of an environment."""
    if env == "shelf":
        from one_deal.shelf.tools import TOOL_SPECS as SHELF_SPECS, call_tool as shelf_call
        return SHELF_SPECS, shelf_call
    if env == "season":
        from one_deal.season.tools import TOOL_SPECS as SEASON_SPECS, call_tool as season_call
        return SEASON_SPECS, season_call
    if env == "demand":
        from one_deal.demand.tools import TOOL_SPECS as DEMAND_SPECS, call_tool as demand_call
        return DEMAND_SPECS, demand_call
    if env == "warehouse":
        from one_deal.warehouse.tools import TOOL_SPECS as WH_SPECS, call_tool as wh_call
        return WH_SPECS, wh_call
    return TOOL_SPECS, call_tool


def dumps_result(env: str, result: dict) -> str:
    return json.dumps(result, separators=(",", ":")) if env in ("shelf", "season", "demand", "warehouse") else json.dumps(result)


class GameState:
    """One episode plus the ordered call log; `snapshot()` is what goes to the record file."""

    def __init__(self, seed: int, record_path: Path, env: str = "one-deal", styles=None):
        self.seed = seed
        self.record_path = record_path
        self.env = env
        self.specs, self._call = env_tools(env)
        if env == "shelf":
            from one_deal.shelf.env import ShelfEpisode
            self.ep = ShelfEpisode(seed)
        elif env == "season":
            from one_deal.season.tools import SeasonToolEpisode
            self.ep = SeasonToolEpisode(seed)
        elif env == "demand":
            from one_deal.demand.tools import DemandToolEpisode
            self.ep = DemandToolEpisode(seed)
        elif env == "warehouse":
            from one_deal.warehouse.tools import WarehouseToolEpisode
            self.ep = WarehouseToolEpisode(seed)
        elif env == "styles":
            from one_deal.styles.env import StyledEpisode
            self.ep = StyledEpisode(seed, styles)
        else:
            self.ep = Episode(seed)
        self.calls: list = []
        self.internal_errors = 0
        self.started_at = _now()

    def call(self, name, arguments) -> dict:
        try:
            result = self._call(self.ep, name, arguments)
        except Exception as e:  # an engine bug, never bad model input (call_tool catches that)
            self.internal_errors += 1
            self.calls.append({"name": name, "arguments": arguments,
                               "result": None, "internal_error": f"{type(e).__name__}: {e}"})
            self.write()
            raise
        self.calls.append({"name": name, "arguments": arguments, "result": result})
        self.write()
        return result

    def snapshot(self) -> dict:
        if self.env == "shelf":
            return self._shelf_snapshot()
        if self.env == "season":
            return self._season_snapshot()
        if self.env in ("demand", "warehouse"):
            ep = self.ep
            return {
                "env": self.env,
                "seed": self.seed,
                "done": ep.done,
                "phase": ep.phase,
                "profit": round(ep.profit, 2),
                "score": ep.result()["score"] if ep.done else None,
                "tool_calls": dict(ep.tool_calls),
                "tool_calls_total": len(self.calls),
                "tool_errors": ep.tool_errors,
                "internal_errors": self.internal_errors,
                "calls": self.calls,
                "started_at": self.started_at,
                "updated_at": _now(),
                "server_pid": os.getpid(),
            }
        ep = self.ep
        kinds = [i["kind"] for i in ep.infos]
        extra = {"env": "styles", "style": ep.s.style} if self.env == "styles" else {}
        return {
            **extra,
            "seed": self.seed,
            "talks_ended": ep.done,
            "outcome": ep.outcome,
            "final_terms": ep.deal.as_dict() if ep.deal is not None else None,
            "score": score_deal(ep.s, ep.deal) if ep.done else None,
            "gain": ep.gain(),
            "messages_used": ep.k,
            "productive_exchanges": ep.brand.n,
            "stalls": kinds.count("stall"),
            "repeated_limits": kinds.count("repeated_limit"),
            "tool_calls": dict(ep.tool_calls),
            "tool_calls_total": len(self.calls),
            "tool_errors": ep.tool_errors,
            "internal_errors": self.internal_errors,
            "calls": self.calls,
            "started_at": self.started_at,
            "updated_at": _now(),
            "server_pid": os.getpid(),
        }

    def _season_snapshot(self) -> dict:
        ep = self.ep
        return {
            "env": "season",
            "seed": self.seed,
            "season_done": ep.done,
            "phase": ep.phase,
            "t": ep.t if not ep.done else None,
            "review": ep.review,
            "profit": ep.profit() if ep.done else None,
            "messages_used": ep.pool_used,
            "tool_calls": dict(ep.tool_calls),
            "tool_calls_total": len(self.calls),
            "tool_errors": ep.tool_errors,
            "internal_errors": self.internal_errors,
            "calls": self.calls,
            "started_at": self.started_at,
            "updated_at": _now(),
            "server_pid": os.getpid(),
        }

    def _shelf_snapshot(self) -> dict:
        ep = self.ep
        kinds = [i["kind"] for i in ep.infos]
        return {
            "env": "shelf",
            "seed": self.seed,
            "shelf_closed": ep.done,
            "end_reason": ep.end_reason,
            "deals": {pid: x.as_dict() for pid, x in ep.deals.items()},
            "score": ep.result()["score"] if ep.done else None,
            "messages_used": ep.used,
            "brand_messages": {pid: t.k for pid, t in ep.talks.items() if t.k},
            "stalls": kinds.count("stall"),
            "repeated_limits": kinds.count("repeated_limit"),
            "tool_calls": dict(ep.tool_calls),
            "tool_calls_total": len(self.calls),
            "tool_errors": ep.tool_errors,
            "internal_errors": self.internal_errors,
            "calls": self.calls,
            "started_at": self.started_at,
            "updated_at": _now(),
            "server_pid": os.getpid(),
        }

    def write(self):
        write_atomic(self.record_path, json.dumps(self.snapshot(), default=repr))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def build_server(state: GameState):
    import mcp.types as types
    from mcp.server.lowlevel import Server

    tools = [types.Tool(name=t["function"]["name"], description=t["function"]["description"],
                        input_schema=t["function"]["parameters"]) for t in state.specs]

    async def on_list_tools(ctx, params):
        return types.ListToolsResult(tools=tools)

    async def on_call_tool(ctx, params):
        args = params.arguments if params.arguments is not None else {}
        result = state.call(params.name, args)
        return types.CallToolResult(content=[types.TextContent(type="text", text=dumps_result(state.env, result))])

    return Server(SERVER_NAME, version="1", on_list_tools=on_list_tools, on_call_tool=on_call_tool)


def main() -> int:
    try:
        seed, rec = read_config()
        env = read_env()
        styles = read_styles() if env == "styles" else None
    except ConfigError as e:
        print(f"one_deal_mcp: refusing to start: {e}", file=sys.stderr)
        return 2
    state = GameState(seed, rec, env, styles)
    state.write()  # a record exists even if no tool is ever called

    import anyio
    from mcp.server.stdio import stdio_server

    server = build_server(state)

    async def run():
        async with stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())

    anyio.run(run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
