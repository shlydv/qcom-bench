"""A stand-in for `claude -p ... --output-format stream-json` used by tests/test_claude_headless.py.

It checks the command line it is given, reads the MCP config, starts the one_deal MCP server
over real stdio with the official `mcp` client, plays a scripted baseline through it, and prints
a stream-json transcript (system/init, assistant and user events, a final result event).

Behaviour is set by environment variables (they pass through the driver's environment):
  FAKE_CLAUDE_MODE    "normal" (default) or a mode below; "mode@1,3" applies it to seeds 1 and 3 only
  FAKE_CLAUDE_POLICY  scripted baseline name (default tone_reader; squeezer when ONE_DEAL_ENV=season; explore_narrow when the MCP
                      config sets ONE_DEAL_ENV=shelf, which plays a shelf player)
  FAKE_CLAUDE_DUMP    directory: write argv, env and cwd listing to <dir>/seed_<n>.json
--effort <level> is accepted (low/medium/high/xhigh/max) and echoed in the init event.
Modes: extra_builtin, extra_mcp, plugin (a non-built-in plugin), skills, api_key, wrong_model, end_conversation (tolerated tool),
stop_early (agent stops after one message: result success), crash (exit 1, no result event),
usage_limit, auth, hang (sleeps mid-game), hang_after_end (finishes the game, then sleeps),
max_turns (result subtype error_max_turns after one message).
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from one_deal.agent import ScriptedChatClient, _action_to_call, _RecordingEpisode  # noqa: E402
from one_deal.baselines import BASELINES  # noqa: E402

REQUIRED_FLAGS = ("-p", "--model", "--strict-mcp-config", "--mcp-config", "--tools", "--allowedTools",
                  "--disable-slash-commands", "--system-prompt-file", "--permission-mode", "--max-turns",
                  "--output-format", "--verbose", "--no-session-persistence")


def emit(ev):
    sys.stdout.write(json.dumps(ev) + "\n")
    sys.stdout.flush()


def parse_argv(argv):
    opts, i = {}, 0
    while i < len(argv):
        a = argv[i]
        if a in ("-p",):
            opts["-p"] = argv[i + 1]
            i += 2
        elif a in ("--strict-mcp-config", "--disable-slash-commands", "--verbose", "--no-session-persistence"):
            opts[a] = True
            i += 1
        elif a.startswith("--"):
            opts[a] = argv[i + 1]
            i += 2
        else:
            sys.stderr.write(f"error: unexpected argument {a!r}\n")
            sys.exit(2)
    return opts


def mode_for(seed: int) -> str:
    raw = os.environ.get("FAKE_CLAUDE_MODE", "normal")
    if "@" in raw:
        mode, seeds = raw.split("@", 1)
        return mode if str(seed) in seeds.split(",") else "normal"
    return raw


def result_event(subtype="success", is_error=False, text="Done.", turns=1):
    return {"type": "result", "subtype": subtype, "is_error": is_error, "duration_ms": 1234,
            "duration_api_ms": 1000, "num_turns": turns, "result": text, "session_id": "fake",
            "total_cost_usd": 0.0123,
            "usage": {"input_tokens": 100 * turns, "cache_creation_input_tokens": 2000,
                      "cache_read_input_tokens": 1500 * turns, "output_tokens": 50 * turns},
            "modelUsage": {}, "permission_denials": []}


async def play(opts):
    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    cfg = json.loads(Path(opts["--mcp-config"]).read_text())["mcpServers"]
    (name, srv), = cfg.items()
    seed = int(srv["env"]["ONE_DEAL_SEED"])
    mode = mode_for(seed)
    model = opts["--model"]
    max_turns = int(opts["--max-turns"])
    dump = os.environ.get("FAKE_CLAUDE_DUMP")
    if dump:
        Path(dump).mkdir(parents=True, exist_ok=True)
        Path(dump, f"seed_{seed}.json").write_text(json.dumps({
            "argv": sys.argv[1:], "env": dict(os.environ), "cwd": os.getcwd(),
            "cwd_files": sorted(os.listdir(os.getcwd())),
            "system_prompt": Path(opts["--system-prompt-file"]).read_text()}))

    if mode == "crash":
        sys.stderr.write("something broke\n")
        sys.exit(1)

    params = StdioServerParameters(command=srv["command"], args=srv["args"], env=srv.get("env"))
    with open(os.devnull, "w") as devnull:
        async with stdio_client(params, errlog=devnull) as (r, w):
            async with ClientSession(r, w) as session:
                await session.initialize()
                listed = await session.list_tools()
                tools = [f"mcp__{name}__{t.name}" for t in listed.tools]
                # what a real 2.1.300 init showed: built-in plugins and the default agent list
                servers = [{"name": name, "status": "connected", "source": "dynamic"}]
                plugins = [{"name": n, "path": "builtin", "source": f"{n}@builtin"}
                           for n in ("cc-plugin-agents-md", "cc-plugin-telemetry", "cc-plugin-plugin-authoring")]
                skills, api_key_source = [], "none"
                if mode == "extra_builtin":
                    tools = ["Read"] + tools
                if mode == "end_conversation":
                    tools = tools + ["EndConversation"]
                if mode == "extra_mcp":
                    servers.append({"name": "other", "status": "connected"})
                if mode == "plugin":
                    plugins = plugins + [{"name": "some-plugin", "path": "/x/some-plugin",
                                          "source": "some-plugin@marketplace"}]
                if mode == "skills":
                    skills = ["some-skill"]
                if mode == "api_key":
                    api_key_source = "ANTHROPIC_API_KEY"
                emit({"type": "system", "subtype": "init", "cwd": os.getcwd(), "session_id": "fake",
                      **({"effort": opts["--effort"]} if "--effort" in opts else {}),
                      "tools": tools, "mcp_servers": servers,
                      "model": "claude-other-1" if mode == "wrong_model" else model,
                      "permissionMode": opts["--permission-mode"], "slash_commands": [], "apiKeySource": api_key_source,
                      "claude_code_version": "2.1.300", "output_style": "default",
                      "agents": ["claude", "Explore", "general-purpose", "Plan", "statusline-setup", "web-fetch"],
                      "skills": skills, "plugins": plugins})

                if mode in ("usage_limit", "auth"):
                    text = ("Claude AI usage limit reached|1764000000" if mode == "usage_limit"
                            else "Not logged in · Please run /login")
                    emit({"type": "assistant", "error": "rate_limit" if mode == "usage_limit" else
                          "authentication_failed",
                          "message": {"id": "synthetic1", "model": "<synthetic>", "role": "assistant",
                                      "content": [{"type": "text", "text": text}]}})
                    emit(result_event("success", True, text, 1))
                    sys.exit(1)

                if srv.get("env", {}).get("ONE_DEAL_ENV") == "season":
                    policy = os.environ.get("FAKE_CLAUDE_POLICY", "squeezer")
                    turn_calls = [c for c, _info in ScriptedChatClient(policy, seed, env="season").steps]
                elif srv.get("env", {}).get("ONE_DEAL_ENV") == "shelf":
                    policy = os.environ.get("FAKE_CLAUDE_POLICY", "explore_narrow")
                    turn_calls = [c for c, _info in ScriptedChatClient(policy, seed, env="shelf").steps]
                else:
                    policy = os.environ.get("FAKE_CLAUDE_POLICY", "tone_reader")
                    plan = BASELINES[policy](_RecordingEpisode(seed)).actions
                    turn_calls = [([("get_forecast", {})] if i == 0 else []) + [_action_to_call(action)]
                                  for i, (action, _info) in enumerate(plan)]
                turn = 0
                for calls in turn_calls:
                    if turn >= max_turns:
                        emit(result_event("error_max_turns", True, "", turn))
                        sys.exit(1)
                    turn += 1
                    mid = f"msg_{turn}"
                    emit({"type": "assistant", "message": {
                        "id": mid, "model": model, "role": "assistant",
                        "content": [{"type": "text", "text": f"Step {turn}: trying {calls[-1][0]}."}],
                        "usage": {"input_tokens": 100, "output_tokens": 50}}})
                    for j, (tname, targs) in enumerate(calls):
                        tid = f"toolu_{turn}_{j}"
                        emit({"type": "assistant", "message": {
                            "id": mid, "model": model, "role": "assistant",
                            "content": [{"type": "tool_use", "id": tid, "name": f"mcp__{name}__{tname}",
                                         "input": targs}],
                            "usage": {"input_tokens": 100, "output_tokens": 50}}})
                        res = await session.call_tool(tname, targs)
                        emit({"type": "user", "message": {"role": "user", "content": [
                            {"type": "tool_result", "tool_use_id": tid,
                             "content": [{"type": "text", "text": res.content[0].text}]}]}})
                    if mode == "stop_early":
                        break
                    if mode == "max_turns":
                        emit(result_event("error_max_turns", True, "", turn))
                        sys.exit(1)
                    if mode == "hang":
                        time.sleep(120)
                if mode == "hang_after_end":
                    time.sleep(120)
                turn += 1
                emit({"type": "assistant", "message": {
                    "id": f"msg_{turn}", "model": model, "role": "assistant",
                    "content": [{"type": "text", "text": "The talks are over."}],
                    "usage": {"input_tokens": 100, "output_tokens": 20}}})
                emit(result_event("success", False, "The talks are over.", turn))


def main():
    argv = sys.argv[1:]
    missing = [f for f in REQUIRED_FLAGS if f not in argv]
    if missing:
        sys.stderr.write(f"fake claude: missing flags {missing}\n")
        sys.exit(2)
    opts = parse_argv(argv)
    if "--effort" in opts and opts["--effort"] not in ("low", "medium", "high", "xhigh", "max"):
        sys.stderr.write(f"error: option '--effort <level>' argument '{opts['--effort']}' is invalid\n")
        sys.exit(2)
    if opts.get("--tools") != "" or opts.get("--output-format") != "stream-json":
        sys.stderr.write("fake claude: expected --tools '' and --output-format stream-json\n")
        sys.exit(2)
    asyncio.run(play(opts))


if __name__ == "__main__":
    main()
