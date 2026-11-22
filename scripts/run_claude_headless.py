#!/usr/bin/env python3
"""Play one-deal (or, with --env shelf / styles / season, those environments') seeds with Claude models through Claude Code's
headless mode (`claude -p`).

Standard library only. One `claude -p` process per episode, run in a fresh empty temp
directory, with no built-in tools and exactly one MCP server (mcp_server/one_deal_mcp.py, which
needs the `mcp` SDK in the Python that runs it). Writes <out>/episodes.jsonl in the record
schema `one_deal.cli report` reads, plus <out>/config.json, the raw stream of every episode
(<out>/streams/) and the server's per-episode record (<out>/server_records/).

Every episode is checked from the stream's system/init event (the cleanliness gate): the model
is the requested one, the tools are exactly the environment's mcp__one_deal__* tools
(EndConversation tolerated), the only
MCP server is one_deal and it is connected, and no plugins are loaded. The first episode runs
alone; if it is unclean the whole run aborts. An auth or usage-limit message stops the run.

See README, "Claude models through Claude Code".
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from one_deal.agent import ABANDONED_SCORE, kickoff, new_usage_totals, shelf_episode_stats, shelf_scenario_parts  # noqa: E402,E501
from one_deal.economics import Terms  # noqa: E402
from one_deal.env import Episode, score_deal  # noqa: E402
from one_deal.runs import CONFIG, EPISODES, STOP, latest_by_seed, load_records  # noqa: E402
from one_deal.styles.scenario import StylesError, parse_styles  # noqa: E402
from one_deal.tools import TOOL_SPECS, call_tool  # noqa: E402

SERVER_SCRIPT = ROOT / "mcp_server" / "one_deal_mcp.py"
SERVER_NAME = "one_deal"
TOOL_PREFIX = f"mcp__{SERVER_NAME}__"
TOOL_NAMES = [t["function"]["name"] for t in TOOL_SPECS]  # one-deal's
TOLERATED_TOOLS = ("EndConversation",)
ENVS = ("one-deal", "shelf", "styles", "season")
# per-environment defaults: a shelf episode has 20 messages plus free calls (the HTTP runner caps
# it at 200 tool calls), against one-deal's 6; a season has 18 messages, 6 order rounds, 3 reviews and the
# free reads (scripted styles need <= 49 tool calls; the HTTP runner caps a season at 300)
DEFAULT_MAX_TURNS = {"one-deal": 30, "shelf": 150, "styles": 30, "season": 300}
DEFAULT_EPISODE_TIMEOUT = {"one-deal": 900.0, "shelf": 3600.0, "styles": 900.0, "season": 5400.0}


def env_tool_names(env: str) -> list:
    if env == "season":
        from one_deal.season.tools import TOOL_SPECS as SEASON_SPECS
        return [t["function"]["name"] for t in SEASON_SPECS]
    if env == "shelf":
        from one_deal.shelf.tools import TOOL_SPECS as SHELF_SPECS
        return [t["function"]["name"] for t in SHELF_SPECS]
    return TOOL_NAMES


def env_call_tool(env: str):
    if env == "season":
        from one_deal.season.tools import call_tool as season_call
        return season_call
    if env == "shelf":
        from one_deal.shelf.tools import call_tool as shelf_call
        return shelf_call
    return call_tool


def new_episode(env: str, seed: int, styles=None):
    if env == "season":
        from one_deal.season.tools import SeasonToolEpisode
        return SeasonToolEpisode(seed)
    if env == "shelf":
        from one_deal.shelf.env import ShelfEpisode
        return ShelfEpisode(seed)
    if env == "styles":
        from one_deal.styles.env import StyledEpisode
        return StyledEpisode(seed, styles)
    return Episode(seed)

# removed from the environment of every claude process (plus every CLAUDE_CODE_* and ANTHROPIC_*
# variable, and ONE_DEAL_* so the parent's settings cannot reach the MCP server)
REMOVED_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_BASE_URL",
               "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "CLAUDECODE",
               "CLAUDE_CONFIG_DIR")
REMOVED_PREFIXES = ("CLAUDE_CODE_", "ANTHROPIC_", "ONE_DEAL_")

# auth / usage-limit messages: any of these stops the whole run
FATAL_RE = re.compile(
    r"usage limit|out of extra usage|credit balance is too low|not logged in|please run /login|"
    r"run /login|invalid api key|authentication_error|authentication failed|oauth token has expired|"
    r"oauth token expired|token has been revoked|billing_error|unknown option|unknown command",
    re.I)
FATAL_ERROR_KINDS = ("authentication_failed", "billing_error", "rate_limit")

HARNESS_NOTE = ("\n\nHOW THIS SESSION WORKS\n"
                "Only tool calls reach the brand, and no one reads plain text. If you end your turn without "
                "calling a tool before the talks have ended, the session ends there and the episode counts as "
                "abandoned.")
SHELF_HARNESS_NOTE = ("\n\nHOW THIS SESSION WORKS\n"
                      "Only tool calls reach the brands, and no one reads plain text. If you end your turn without "
                      "calling a tool before the shelf has closed, the session ends there and the shelf is closed "
                      "as if you had called finish.")


SEASON_HARNESS_NOTE = ("\n\nHOW THIS SESSION WORKS\n"
                       "Only tool calls reach the brands and the market, and no one reads plain text. If you end your "
                       "turn without calling a tool before the season is over, the session ends there and the rest of "
                       "the season is played by default: open reviews are closed with no further action and nothing "
                       "is ordered.")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- per-episode inputs

def _name_re(names) -> re.Pattern:
    return re.compile(r"(?<![\w])(" + "|".join(map(re.escape, names)) + r")(?![\w])")


_NAME_RE = _name_re(TOOL_NAMES)


def prefixed(text: str, names=None) -> str:
    """Tool names as the agent sees them: get_status -> mcp__one_deal__get_status."""
    rx = _NAME_RE if names is None else _name_re(names)
    return rx.sub(lambda m: TOOL_PREFIX + m.group(1), text)


def system_prompt(ep, harness_note: bool = True, env: str = "one-deal") -> str:
    if env == "season":
        return prefixed(ep.agent_brief(), env_tool_names(env)) + (SEASON_HARNESS_NOTE if harness_note else "")
    if env == "shelf":
        return prefixed(ep.agent_brief(), env_tool_names(env)) + (SHELF_HARNESS_NOTE if harness_note else "")
    return prefixed(ep.agent_brief()) + (HARNESS_NOTE if harness_note else "")


def kickoff_text(ep, env: str = "one-deal") -> str:
    if env == "season":
        from one_deal.season.brief import kickoff as season_kickoff
        return prefixed(season_kickoff(ep), env_tool_names(env))
    if env == "shelf":
        from one_deal.shelf.env import kickoff as shelf_kickoff
        return prefixed(shelf_kickoff(ep), env_tool_names(env))
    return prefixed(kickoff(ep))


def default_server_python() -> str:
    venv = ROOT / ".venv" / "bin" / "python"
    return str(venv) if venv.exists() else sys.executable


def mcp_config(seed: int, record_path: Path, server_python: str, env: str = "one-deal", styles=None) -> dict:
    srv_env = {"ONE_DEAL_SEED": str(seed), "ONE_DEAL_RECORD": str(Path(record_path).absolute())}
    if env != "one-deal":
        srv_env["ONE_DEAL_ENV"] = env
    if env == "styles" and styles:
        srv_env["ONE_DEAL_STYLES"] = ",".join(styles)
    return {"mcpServers": {SERVER_NAME: {
        "type": "stdio",
        "command": str(Path(server_python).absolute()),
        "args": [str(SERVER_SCRIPT)],
        "env": srv_env,
    }}}


def build_command(claude_bin: str, prompt: str, model: str, mcp_config_path: Path, system_prompt_path: Path,
                  max_turns: int, effort: Optional[str] = None) -> list:
    return [claude_bin, "-p", prompt,
            "--model", model,
            *(["--effort", effort] if effort else []),
            "--strict-mcp-config",
            "--mcp-config", str(mcp_config_path),
            "--tools", "",
            "--allowedTools", f"{TOOL_PREFIX}*",
            "--disable-slash-commands",
            "--system-prompt-file", str(system_prompt_path),
            "--permission-mode", "dontAsk",
            "--max-turns", str(max_turns),
            "--output-format", "stream-json",
            "--verbose",
            "--no-session-persistence"]


def child_env(config_dir: Path, base: Optional[dict] = None) -> dict:
    env = dict(os.environ if base is None else base)
    for k in list(env):
        if k in REMOVED_ENV or k.startswith(REMOVED_PREFIXES):
            del env[k]
    env["CLAUDE_CONFIG_DIR"] = str(config_dir)
    return env


def prepare_episode(seed: int, a, out: Path) -> dict:
    """Fresh empty temp dir (the claude working directory) holding the system prompt file and the
    MCP config. The server record goes to <out>/server_records/, outside that directory."""
    env = getattr(a, "env", "one-deal")
    styles = getattr(a, "styles", None)
    ep = new_episode(env, seed, styles)
    workdir = Path(tempfile.mkdtemp(prefix=f"one_deal_s{seed}_")).resolve()
    record_path = (out / "server_records" / f"seed_{seed}.json").absolute()
    sp_path = workdir / "system_prompt.txt"
    cfg_path = workdir / "mcp_config.json"
    sp = system_prompt(ep, harness_note=not a.no_harness_note, env=env)
    cfg = mcp_config(seed, record_path, a.server_python, env, styles)
    sp_path.write_text(sp)
    cfg_path.write_text(json.dumps(cfg, indent=2))
    prompt = kickoff_text(ep, env)
    cmd = build_command(a.claude_bin, prompt, a.model, cfg_path, sp_path, a.max_turns, a.effort)
    return {"ep": ep, "workdir": workdir, "record_path": record_path, "system_prompt_path": sp_path,
            "mcp_config_path": cfg_path, "system_prompt": sp, "mcp_config": cfg, "prompt": prompt, "cmd": cmd}


# ---------------------------------------------------------------- the cleanliness gate

INIT_FACT_KEYS = ("model", "tools", "mcp_servers", "plugins", "permissionMode", "apiKeySource",
                  "claude_code_version", "slash_commands", "skills", "agents", "output_style", "cwd")


def _is_builtin_plugin(p) -> bool:
    """A plugin that ships inside Claude Code: path "builtin" or source "...@builtin"."""
    if not isinstance(p, dict):
        return False
    src = p.get("source")
    return p.get("path") == "builtin" or (isinstance(src, str) and src.endswith("@builtin"))


def check_init(init: Optional[dict], model: str, tool_names=None) -> dict:
    """{"clean": bool, "problems": [...], "tolerated": [...], "notes": [...], "facts": {...}}.
    tool_names: the environment's game tools (default one-deal's)."""
    tool_names = TOOL_NAMES if tool_names is None else list(tool_names)
    if not isinstance(init, dict):
        return {"clean": False, "problems": ["no system/init event in the stream"], "tolerated": [],
                "notes": [], "facts": None}
    facts = {k: init.get(k) for k in INIT_FACT_KEYS if k in init}
    problems, tolerated, notes = [], [], []
    got = init.get("model")
    if not (isinstance(got, str) and (got == model or got.startswith(model + "-"))):
        problems.append(f"model is {got!r}, requested {model!r}")
    tools = init.get("tools")
    if not isinstance(tools, list):
        problems.append(f"tool list missing or not a list: {tools!r}")
        tools = []
    seen = set()
    for t in tools:
        name = t if isinstance(t, str) else (t.get("name") if isinstance(t, dict) else repr(t))
        if isinstance(name, str) and name.startswith(TOOL_PREFIX) and name[len(TOOL_PREFIX):] in tool_names:
            seen.add(name[len(TOOL_PREFIX):])
        elif name in TOLERATED_TOOLS:
            tolerated.append(name)
        else:
            problems.append(f"extra tool {name!r}")
    missing = [t for t in tool_names if t not in seen]
    if missing:
        problems.append(f"game tools missing: {', '.join(missing)}")
    servers = init.get("mcp_servers")
    if not isinstance(servers, list):
        problems.append(f"mcp_servers missing or not a list: {servers!r}")
        servers = []
    for s in servers:
        name = s.get("name") if isinstance(s, dict) else s
        status = s.get("status") if isinstance(s, dict) else None
        if name != SERVER_NAME:
            problems.append(f"extra MCP server {name!r} (status {status!r})")
        elif status != "connected":
            problems.append(f"MCP server {SERVER_NAME!r} is {status!r}, not connected")
    if not any((s.get("name") if isinstance(s, dict) else s) == SERVER_NAME for s in servers):
        problems.append(f"MCP server {SERVER_NAME!r} not listed")
    plugins = init.get("plugins")
    builtin = []
    if "plugins" not in init:
        notes.append("init event has no plugins field")
    elif not isinstance(plugins, list):
        problems.append(f"plugins field is not a list: {plugins!r}")
    else:
        for p in plugins:
            if _is_builtin_plugin(p):
                builtin.append(p.get("name") or p.get("source"))
            else:
                problems.append(f"non-built-in plugin loaded: {p!r}")
    facts["builtin_plugins"] = builtin
    for key in ("skills", "slash_commands"):
        if key not in init:
            notes.append(f"init event has no {key} field")
        elif init.get(key):
            problems.append(f"{key} not empty: {init.get(key)!r}")
    if init.get("apiKeySource") != "none":
        problems.append(f"apiKeySource is {init.get('apiKeySource')!r}, not 'none' (not on the subscription login)")
    # `agents` is tolerated (no Agent tool is available to call them); it is kept in `facts`
    return {"clean": not problems, "problems": problems, "tolerated": tolerated, "notes": notes, "facts": facts}


# ---------------------------------------------------------------- running one process

def _killpg(proc, sig):
    try:
        os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def run_process(cmd: list, cwd: Path, env: dict, timeout: float, abort: threading.Event,
                on_event: Callable[[dict], Optional[str]]) -> dict:
    """Run one claude process, reading stream-json lines as they come. `on_event` may return a
    reason string to kill the process at once (an unclean init)."""
    t0 = time.monotonic()
    proc = subprocess.Popen(cmd, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                            start_new_session=True)
    lines, err_chunks = [], []
    kill_reason = []

    def read_out():
        for line in proc.stdout:
            lines.append(line)
            s = line.strip()
            if not s:
                continue
            try:
                ev = json.loads(s)
            except json.JSONDecodeError:
                continue
            if isinstance(ev, dict) and not kill_reason:
                r = on_event(ev)
                if r:
                    kill_reason.append(r)

    def read_err():
        for chunk in proc.stderr:
            err_chunks.append(chunk)

    th = [threading.Thread(target=read_out, daemon=True), threading.Thread(target=read_err, daemon=True)]
    for t in th:
        t.start()
    timed_out = aborted = False
    while proc.poll() is None:
        if time.monotonic() - t0 > timeout:
            timed_out = True
            break
        if abort.is_set():
            aborted = True
            break
        if kill_reason:
            break
        time.sleep(0.05)
    if proc.poll() is None:
        _killpg(proc, signal.SIGTERM)
        try:
            proc.wait(3)
        except subprocess.TimeoutExpired:
            _killpg(proc, signal.SIGKILL)
            proc.wait()
    _killpg(proc, signal.SIGKILL)  # leftovers (the MCP server) in the same process group
    for t in th:
        t.join(5)
    return {"lines": lines, "stderr": "".join(err_chunks), "exit_code": proc.returncode, "timed_out": timed_out,
            "aborted": aborted, "killed_for": kill_reason[0] if kill_reason else None,
            "wall_s": round(time.monotonic() - t0, 3)}


# ---------------------------------------------------------------- parsing the stream

def parse_stream(lines: list) -> dict:
    init, result = None, None
    turns, order = {}, []
    tool_results = []
    bad = 0
    for line in lines:
        s = line.strip()
        if not s:
            continue
        try:
            ev = json.loads(s)
        except json.JSONDecodeError:
            bad += 1
            continue
        if not isinstance(ev, dict):
            continue
        typ = ev.get("type")
        if typ == "system" and ev.get("subtype") == "init" and init is None:
            init = ev
        elif typ == "assistant":
            msg = ev.get("message") if isinstance(ev.get("message"), dict) else {}
            mid = msg.get("id") or f"_anon{len(order)}"
            if mid not in turns:
                turns[mid] = {"id": mid, "model": msg.get("model"), "text": [], "tool_uses": [], "usage": None,
                              "synthetic": msg.get("model") == "<synthetic>", "error": None}
                order.append(mid)
            t = turns[mid]
            if ev.get("error"):
                t["error"] = ev.get("error")
            if isinstance(msg.get("usage"), dict):
                t["usage"] = msg["usage"]
            for b in msg.get("content") or []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text" and isinstance(b.get("text"), str):
                    t["text"].append(b["text"])
                elif b.get("type") == "tool_use":
                    t["tool_uses"].append({"id": b.get("id"), "name": b.get("name"), "input": b.get("input")})
        elif typ == "user":
            msg = ev.get("message") if isinstance(ev.get("message"), dict) else {}
            content = msg.get("content")
            for b in content if isinstance(content, list) else []:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    tool_results.append({"tool_use_id": b.get("tool_use_id"), "is_error": bool(b.get("is_error"))})
        elif typ == "result":
            result = ev
    return {"init": init, "turns": [turns[m] for m in order], "tool_results": tool_results, "result": result,
            "bad_lines": bad}


def fatal_message(parsed: dict, stderr: str) -> Optional[str]:
    """An auth or usage-limit message (or a rejected command line) anywhere it can show up."""
    texts = [stderr or ""]
    res = parsed.get("result")
    if isinstance(res, dict):
        for k in ("result", "error", "errors"):
            v = res.get(k)
            if v:
                texts.append(v if isinstance(v, str) else json.dumps(v))
    for t in parsed.get("turns", []):
        if t.get("error") in FATAL_ERROR_KINDS:
            return f"assistant error {t['error']}: {' '.join(t['text'])[:200]}"
        if t.get("synthetic") or t.get("error"):
            texts.append(" ".join(t["text"]))
    for x in texts:
        m = FATAL_RE.search(x)
        if m:
            i = m.start()
            return x[max(0, i - 80): i + 160].strip()
    return None


# ---------------------------------------------------------------- the episode record

def _usage(parsed: dict, n_calls: int) -> tuple:
    tot = new_usage_totals()
    tot["model_calls"] = n_calls
    res = parsed.get("result") or {}
    u = res.get("usage") if isinstance(res.get("usage"), dict) else None
    if u is None:
        return tot, None
    num = lambda k: int(u.get(k) or 0) if isinstance(u.get(k), (int, float)) else 0
    inp, cc, cr, out = (num("input_tokens"), num("cache_creation_input_tokens"), num("cache_read_input_tokens"),
                        num("output_tokens"))
    tot["calls_with_usage"] = n_calls
    tot["prompt_tokens"] = inp + cc + cr
    tot["prompt_cache_hit_tokens"] = cr
    tot["prompt_cache_miss_tokens"] = inp + cc
    tot["completion_tokens"] = out
    return tot, {"prompt_tokens": inp + cc + cr, "completion_tokens": out, "total_tokens": inp + cc + cr + out}


def _replay(seed: int, calls: list, env: str = "one-deal", styles=None):
    """(ok, episode): replay the server's call log on a fresh episode; ok if every result is the same."""
    ep = new_episode(env, seed, styles)
    call = env_call_tool(env)
    for c in calls:
        if c.get("internal_error"):
            return False, ep
        got = json.loads(json.dumps(call(ep, c.get("name"), c.get("arguments"))))
        if got != json.loads(json.dumps(c.get("result"))):
            return False, ep
    return True, ep


def _replay_ok(seed: int, calls: list, env: str = "one-deal", styles=None) -> bool:
    """Replaying the server's call log on a fresh episode gives the same results."""
    return _replay(seed, calls, env, styles)[0]


def _text_only_before_end(turns: list, calls: list, end_key: str = "talks_ended") -> int:
    """Assistant turns with no tool call while the talks (shelf: the shelf) were still open (the
    closing summary after the end is not counted). Assumes every tool call in the stream reached
    the server."""
    end_at = next((i for i, c in enumerate(calls) if (c.get("result") or {}).get(end_key)), None)
    n_seen, count = 0, 0
    for t in turns:
        if end_at is not None and n_seen > end_at:
            break
        if not t["tool_uses"]:
            count += 1
        n_seen += len(t["tool_uses"])
    return count


def _status(proc: dict, parsed: dict, gate: dict, server: Optional[dict], fatal: Optional[str], ended: bool,
            foreign: list, replay_ok) -> tuple:
    """(status, reason, error) of one episode; shared by both environments."""
    res = parsed.get("result")
    status, reason, error = None, None, None
    if fatal:
        status, error = "error", f"auth_or_usage_limit: {fatal}"
    elif not gate["clean"] and gate["facts"] is not None:
        status, reason, error = "error", "unclean_harness", "unclean_harness: " + "; ".join(gate["problems"])
    elif foreign:
        status, reason, error = "error", "unclean_harness", f"unclean_harness: agent called {', '.join(foreign)}"
    elif replay_ok is False:
        status, error = "error", "server record does not replay to the same results"
    elif proc["timed_out"] and (gate["facts"] is None or server is None):
        status, error = "error", "timed out before the session started (no init event or no server record)"
    elif proc["timed_out"]:
        status, reason = ("done", None) if ended else ("abandoned", "timeout")
    elif proc.get("killed_for"):
        status, error = "error", f"killed: {proc['killed_for']}"
    elif not isinstance(res, dict):
        status, error = "error", f"no result event (exit code {proc['exit_code']})" + (
            "; no system/init event" if gate["facts"] is None else "") + (
            "; no server record" if server is None else "")
    elif server is None:
        status, error = "error", "no server record (the MCP server never started or wrote nothing)"
    elif res.get("subtype") == "error_max_turns":
        status, reason = ("done", None) if ended else ("abandoned", "max_turns")
    elif proc["exit_code"] != 0:
        status, error = "error", f"exit code {proc['exit_code']} (result subtype {res.get('subtype')!r})"
    elif res.get("is_error"):
        status, error = "error", f"result is_error (subtype {res.get('subtype')!r}): {str(res.get('result'))[:200]}"
    elif ended:
        status = "done"
    else:
        status, reason = "abandoned", "agent_stopped"
    if status == "error" and gate["facts"] is None and proc["stderr"].strip():
        error += f" | stderr: {proc['stderr'].strip()[-300:]}"
    return status, reason, error


def _harness_fields(proc: dict, parsed: dict, gate: dict, calls: list, turns: list, replay_ok) -> dict:
    """Driver fields shared by both environments' records."""
    res = parsed.get("result")
    stream_uses = [u for t in parsed["turns"] for u in t["tool_uses"]]
    usage_totals, usage = _usage(parsed, len(turns))
    return {
        "stream_tool_uses": len(stream_uses),
        "stream_tool_errors": sum(r["is_error"] for r in parsed["tool_results"]),
        "tolerated_tools_used": sorted({u["name"] for u in stream_uses if u["name"] in TOLERATED_TOOLS}),
        "model_turns": len(turns),
        "num_turns": res.get("num_turns") if isinstance(res, dict) else None,
        "api_retries": 0,
        "usage": usage,
        "usage_calls": [t["usage"] for t in turns],
        "usage_totals": usage_totals,
        "claude_usage": res.get("usage") if isinstance(res, dict) else None,
        "claude_model_usage": res.get("modelUsage") if isinstance(res, dict) else None,
        "cost_usd_client_estimate": res.get("total_cost_usd") if isinstance(res, dict) else None,
        "latency_s": {"total": proc["wall_s"], "model_calls": []},
        "wall_time_s": proc["wall_s"],
        "duration_ms": res.get("duration_ms") if isinstance(res, dict) else None,
        "duration_api_ms": res.get("duration_api_ms") if isinstance(res, dict) else None,
        "exit_code": proc["exit_code"],
        "timed_out": proc["timed_out"],
        "result_subtype": res.get("subtype") if isinstance(res, dict) else None,
        "result_is_error": res.get("is_error") if isinstance(res, dict) else None,
        "permission_denials": res.get("permission_denials") if isinstance(res, dict) else None,
        "replay_consistent": replay_ok,
        "gate": gate,
        "calls": calls,
        "assistant_turns": [{"turn": i + 1, "text": "\n".join(t["text"]),
                             "tool_uses": [{"name": u["name"], "input": u["input"]} for u in t["tool_uses"]]}
                            for i, t in enumerate(turns)],
        "final_result_text": res.get("result") if isinstance(res, dict) else None,
        "bad_stream_lines": parsed["bad_lines"],
    }


def _foreign_tools(parsed: dict) -> list:
    stream_uses = [u for t in parsed["turns"] for u in t["tool_uses"]]
    return sorted({u["name"] for u in stream_uses
                   if not (isinstance(u["name"], str) and u["name"].startswith(TOOL_PREFIX))
                   and u["name"] not in TOLERATED_TOOLS})


def build_shelf_record(seed: int, model: str, proc: dict, parsed: dict, gate: dict, server: Optional[dict],
                       fatal: Optional[str]) -> dict:
    """Shelf episode record. The score comes from replaying the server's call log through
    shelf.tools.call_tool (which must give the same results); when the agent stopped before the
    shelf closed (agent_stopped, max_turns, timeout) the replayed episode is closed as if it had
    called finish, so signed deals count, and the record is abandoned with that reason."""
    turns = [t for t in parsed["turns"] if not t["synthetic"]]
    calls = (server or {}).get("calls") or []
    ended = bool(server and server.get("shelf_closed"))
    replay_ok, ep = _replay(seed, calls, "shelf") if server else (None, new_episode("shelf", seed))
    status, reason, error = _status(proc, parsed, gate, server, fatal, ended, _foreign_tools(parsed), replay_ok)
    if status == "abandoned":
        ep.finish()
    stats = shelf_episode_stats(ep)
    if status == "error":
        sc, outcome = None, "error"
    else:
        sc, outcome = stats["score"], ("abandoned" if status == "abandoned" else ep.end_reason)
    rec = {"seed": seed, "env": "shelf", "model": model, "harness": "claude_code_headless", "status": status,
           "score": sc, "outcome": outcome, "abandoned": status == "abandoned",
           "abandon_reason": reason if status == "abandoned" else None,
           "error_reason": reason if status == "error" else None, "error": error,
           "shelf_closed": ended, "server_end_reason": (server or {}).get("end_reason")}
    rec.update({k: v for k, v in stats.items() if k != "score"})
    rec.update({"tool_calls": dict(ep.tool_calls), "tool_calls_total": len(calls), "tool_errors": ep.tool_errors,
                "text_only_turns": _text_only_before_end(turns, calls, "shelf_closed")})
    rec.update(_harness_fields(proc, parsed, gate, calls, turns, replay_ok))
    rec["scenario"] = shelf_scenario_parts(ep.s)
    return rec


def build_season_record(seed: int, model: str, proc: dict, parsed: dict, gate: dict, server: Optional[dict],
                        fatal: Optional[str]) -> dict:
    """Season episode record. The score comes from replaying the server's call log through
    season.tools.call_tool (which must give the same results); when the agent stopped before the season
    was over (agent_stopped, max_turns, timeout) the replayed episode is completed by the fixed default
    (close open reviews with no further action, order nothing) and the record is abandoned with that
    reason."""
    from one_deal.season.tools import complete_abandoned, season_episode_stats, season_scenario_parts
    turns = [t for t in parsed["turns"] if not t["synthetic"]]
    calls = (server or {}).get("calls") or []
    ended = bool(server and server.get("season_done"))
    replay_ok, ep = _replay(seed, calls, "season") if server else (None, new_episode("season", seed))
    status, reason, error = _status(proc, parsed, gate, server, fatal, ended, _foreign_tools(parsed), replay_ok)
    stopped_at = None
    if status == "abandoned":
        stopped_at = complete_abandoned(ep)
    if status == "error":
        stats = dict(ep.result(score=False))
        stats.pop("seed", None)
        stats["engine_errors"] = stats.pop("errors")
        sc, outcome = None, "error"
    else:
        stats = season_episode_stats(ep)
        sc, outcome = stats["score"], ("abandoned" if status == "abandoned" else "done")
    rec = {"seed": seed, "env": "season", "model": model, "harness": "claude_code_headless", "status": status,
           "score": sc, "outcome": outcome, "abandoned": status == "abandoned",
           "abandon_reason": reason if status == "abandoned" else None, "abandoned_at": stopped_at,
           "error_reason": reason if status == "error" else None, "error": error,
           "season_done": ended}
    rec.update({k: v for k, v in stats.items() if k != "score"})
    rec.update({"tool_calls": dict(ep.tool_calls), "tool_calls_total": len(calls), "tool_errors": ep.tool_errors,
                "text_only_turns": _text_only_before_end(turns, calls, "done")})
    rec.update(_harness_fields(proc, parsed, gate, calls, turns, replay_ok))
    rec["scenario"] = season_scenario_parts(ep.s)
    return rec


def build_record(seed: int, model: str, proc: dict, parsed: dict, gate: dict, server: Optional[dict],
                 fatal: Optional[str], env: str = "one-deal", styles=None) -> dict:
    ep = new_episode(env, seed, styles) if env == "styles" else Episode(seed)
    s = ep.s
    turns = [t for t in parsed["turns"] if not t["synthetic"]]
    res = parsed.get("result")
    calls = (server or {}).get("calls") or []
    ended = bool(server and server.get("talks_ended"))
    stream_uses = [u for t in parsed["turns"] for u in t["tool_uses"]]
    foreign = sorted({u["name"] for u in stream_uses
                      if not (isinstance(u["name"], str) and u["name"].startswith(TOOL_PREFIX))
                      and u["name"] not in TOLERATED_TOOLS})
    status, reason, error = None, None, None
    replay_ok = _replay_ok(seed, calls, env, styles) if env == "styles" and server else (
        _replay_ok(seed, calls) if server else None)
    if fatal:
        status, error = "error", f"auth_or_usage_limit: {fatal}"
    elif not gate["clean"] and gate["facts"] is not None:
        status, reason, error = "error", "unclean_harness", "unclean_harness: " + "; ".join(gate["problems"])
    elif foreign:
        status, reason, error = "error", "unclean_harness", f"unclean_harness: agent called {', '.join(foreign)}"
    elif replay_ok is False:
        status, error = "error", "server record does not replay to the same results"
    elif proc["timed_out"] and (gate["facts"] is None or server is None):
        status, error = "error", "timed out before the session started (no init event or no server record)"
    elif proc["timed_out"]:
        status, reason = ("done", None) if ended else ("abandoned", "timeout")
    elif proc.get("killed_for"):
        status, error = "error", f"killed: {proc['killed_for']}"
    elif not isinstance(res, dict):
        status, error = "error", f"no result event (exit code {proc['exit_code']})" + (
            "; no system/init event" if gate["facts"] is None else "") + (
            "; no server record" if server is None else "")
    elif server is None:
        status, error = "error", "no server record (the MCP server never started or wrote nothing)"
    elif res.get("subtype") == "error_max_turns":
        status, reason = ("done", None) if ended else ("abandoned", "max_turns")
    elif proc["exit_code"] != 0:
        status, error = "error", f"exit code {proc['exit_code']} (result subtype {res.get('subtype')!r})"
    elif res.get("is_error"):
        status, error = "error", f"result is_error (subtype {res.get('subtype')!r}): {str(res.get('result'))[:200]}"
    elif ended:
        status = "done"
    else:
        status, reason = "abandoned", "agent_stopped"

    deal = None
    if status == "done":
        ft = server.get("final_terms")
        deal = Terms(ft["wholesale_price"], ft["listing_fee"], ft["revenue_share"]) if ft else None
        sc, outcome = score_deal(s, deal), server.get("outcome")
    elif status == "abandoned":
        sc, outcome = ABANDONED_SCORE, "abandoned"
    else:
        sc, outcome = None, "error"
    if status == "error" and gate["facts"] is None and proc["stderr"].strip():
        error += f" | stderr: {proc['stderr'].strip()[-300:]}"
    usage_totals, usage = _usage(parsed, len(turns))
    hidden = s.hidden()
    hidden.update({"S": s.S, "ballpark_limit": s.ballpark_limit, "U_R_list": s.U_R_list,
                   "tone": s.tone, "best_gain": max(s.U_R_star - s.V_R, 0.0)})
    srv = server or {}
    rec = {
        "seed": seed,
        "model": model,
        "harness": "claude_code_headless",
        "status": status,
        "score": sc,
        "outcome": outcome,
        "abandoned": status == "abandoned",
        "abandon_reason": reason if status == "abandoned" else None,
        "error_reason": reason if status == "error" else None,
        "error": error,
        "final_terms": srv.get("final_terms") if status == "done" else None,
        "gain": srv.get("gain", 0.0) if status == "done" else 0.0,
        "talks_ended": ended,
        "server_outcome": srv.get("outcome"),
        "messages_used": srv.get("messages_used", 0),
        "productive_exchanges": srv.get("productive_exchanges", 0),
        "stalls": srv.get("stalls", 0),
        "repeated_limits": srv.get("repeated_limits", 0),
        "early_close": deal is not None and srv.get("messages_used", 0) < s.K,
        "tool_calls": dict(srv.get("tool_calls") or {}),
        "tool_calls_total": len(calls),
        "tool_errors": srv.get("tool_errors", 0),
        "stream_tool_uses": len(stream_uses),
        "stream_tool_errors": sum(r["is_error"] for r in parsed["tool_results"]),
        "tolerated_tools_used": sorted({u["name"] for u in stream_uses if u["name"] in TOLERATED_TOOLS}),
        "text_only_turns": _text_only_before_end(turns, calls),
        "model_turns": len(turns),
        "num_turns": res.get("num_turns") if isinstance(res, dict) else None,
        "api_retries": 0,
        "usage": usage,
        "usage_calls": [t["usage"] for t in turns],
        "usage_totals": usage_totals,
        "claude_usage": res.get("usage") if isinstance(res, dict) else None,
        "claude_model_usage": res.get("modelUsage") if isinstance(res, dict) else None,
        "cost_usd_client_estimate": res.get("total_cost_usd") if isinstance(res, dict) else None,
        "latency_s": {"total": proc["wall_s"], "model_calls": []},
        "wall_time_s": proc["wall_s"],
        "duration_ms": res.get("duration_ms") if isinstance(res, dict) else None,
        "duration_api_ms": res.get("duration_api_ms") if isinstance(res, dict) else None,
        "exit_code": proc["exit_code"],
        "timed_out": proc["timed_out"],
        "result_subtype": res.get("subtype") if isinstance(res, dict) else None,
        "result_is_error": res.get("is_error") if isinstance(res, dict) else None,
        "permission_denials": res.get("permission_denials") if isinstance(res, dict) else None,
        "replay_consistent": replay_ok,
        "gate": gate,
        "calls": calls,
        "assistant_turns": [{"turn": i + 1, "text": "\n".join(t["text"]),
                             "tool_uses": [{"name": u["name"], "input": u["input"]} for u in t["tool_uses"]]}
                            for i, t in enumerate(turns)],
        "final_result_text": res.get("result") if isinstance(res, dict) else None,
        "bad_stream_lines": parsed["bad_lines"],
        "scenario": {"public": s.public(), "hidden": hidden},
    }
    if env == "styles":
        rec["env"] = "styles"
    return rec


def run_one(seed: int, a, out: Path, abort: threading.Event) -> dict:
    """Play one seed. Returns {"record": dict | None (None when killed by a run abort),
    "fatal": str | None, "gate": dict}."""
    prep = prepare_episode(seed, a, out)
    try:
        rec_path = prep["record_path"]
        rec_path.parent.mkdir(parents=True, exist_ok=True)
        if rec_path.exists():
            rec_path.unlink()  # never read a stale record from an earlier attempt
        gate_box = {}

        def on_event(ev):
            if ev.get("type") == "system" and ev.get("subtype") == "init" and "gate" not in gate_box:
                g = check_init(ev, a.model, env_tool_names(a.env))
                gate_box["gate"] = g
                if not g["clean"]:
                    return "unclean_harness: " + "; ".join(g["problems"])
            return None

        proc = run_process(prep["cmd"], prep["workdir"], child_env(a.config_dir), a.episode_timeout, abort, on_event)
        streams = out / "streams"
        streams.mkdir(parents=True, exist_ok=True)
        (streams / f"seed_{seed}.jsonl").write_text("".join(proc["lines"]))
        (streams / f"seed_{seed}.stderr.txt").write_text(proc["stderr"])
        parsed = parse_stream(proc["lines"])
        gate = gate_box.get("gate") or check_init(parsed["init"], a.model, env_tool_names(a.env))
        if proc["aborted"]:
            return {"record": None, "fatal": None, "gate": gate}
        try:
            server = json.loads(rec_path.read_text()) if rec_path.exists() else None
        except (OSError, json.JSONDecodeError):
            server = None
        fatal = fatal_message(parsed, proc["stderr"])
        env = getattr(a, "env", "one-deal")
        if env == "season":
            rec = build_season_record(seed, a.model, proc, parsed, gate, server, fatal)
        elif env == "shelf":
            rec = build_shelf_record(seed, a.model, proc, parsed, gate, server, fatal)
        elif env == "styles":
            rec = build_record(seed, a.model, proc, parsed, gate, server, fatal, "styles",
                               getattr(a, "styles", None))
        else:
            rec = build_record(seed, a.model, proc, parsed, gate, server, fatal)
        rec["effort"] = a.effort
        return {"record": rec, "fatal": fatal, "gate": gate}
    finally:
        shutil.rmtree(prep["workdir"], ignore_errors=True)


# ---------------------------------------------------------------- the run

def _write_config(out: Path, cfg: dict):
    path = out / CONFIG
    if path.exists():
        try:
            old = json.loads(path.read_text())
        except json.JSONDecodeError:
            old = {}
        cfg["first_started_at"] = old.get("first_started_at", old.get("started_at"))
        cfg["resumed"] = old.get("resumed", 0) + 1
        for k in ("harness_init",):
            if k in old and k not in cfg:
                cfg[k] = old[k]
    else:
        cfg["first_started_at"] = _now()
        cfg["resumed"] = 0
    cfg["started_at"] = _now()
    path.write_text(json.dumps(cfg, indent=2) + "\n")


def _update_config(out: Path, **fields):
    path = out / CONFIG
    try:
        cfg = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        cfg = {}
    cfg.update(fields)
    path.write_text(json.dumps(cfg, indent=2) + "\n")


def dry_run(a, out: Path, log=print) -> int:
    prep = prepare_episode(a.seed, a, out)
    removed = sorted(k for k in os.environ if k in REMOVED_ENV or k.startswith(REMOVED_PREFIXES))
    log(f"dry run for seed {a.seed}; nothing was run. Files kept in {prep['workdir']}")
    log(f"env: {a.env}   model: {a.model}   effort: {a.effort or 'not given (no --effort flag passed)'}   "
        f"max turns: {a.max_turns}   episode timeout: {a.episode_timeout:g}s")
    log("")
    log("command (working directory: that temp directory):")
    log(shlex.join(prep["cmd"]))
    log("")
    log(f"environment: CLAUDE_CONFIG_DIR={a.config_dir}; removed: "
        f"{', '.join(REMOVED_ENV[:-1])}, every CLAUDE_CODE_*, ANTHROPIC_* and ONE_DEAL_* variable "
        f"(present now: {', '.join(removed) or 'none'})")
    log("")
    log(f"--- {prep['mcp_config_path']} ---")
    log(json.dumps(prep["mcp_config"], indent=2))
    log("")
    log(f"--- {prep['system_prompt_path']} ---")
    log(prep["system_prompt"])
    log("")
    log("--- prompt (the kickoff) ---")
    log(prep["prompt"])
    return 0


def settings_clash(out: Path, model: str, effort: Optional[str], env: str = "one-deal",
                   styles=None) -> Optional[str]:
    """Why resuming into `out` with this model, effort and environment would mix settings, or None.
    A config written before --effort existed has no `effort` key: that run passed no flag (null).
    A config or record without an `env` key is one-deal's."""
    path = out / CONFIG
    if path.exists():
        try:
            old = json.loads(path.read_text())
        except json.JSONDecodeError:
            return f"{path} is not valid JSON, so the recorded model and effort cannot be checked"
        if (old.get("env") or "one-deal") != env:
            return f"{out} was run with --env {old.get('env') or 'one-deal'}, this run asks for --env {env}"
        if env == "styles":
            old_styles = tuple(old["styles"]) if old.get("styles") else None
            if old_styles != (tuple(styles) if styles else None):
                return (f"{out} was run with --styles {','.join(old_styles) if old_styles else '(all)'}, "
                        f"this run asks for --styles {','.join(styles) if styles else '(all)'}")
        if old.get("model") != model:
            return f"{out} was run with --model {old.get('model')!r}, this run asks for {model!r}"
        if old.get("effort") != effort:
            return (f"{out} was run with --effort {old.get('effort')!r} (null = flag not passed), "
                    f"this run asks for {effort!r}")
    recs = load_records(out)
    envs = {r.get("env") or "one-deal" for r in recs}
    if envs - {env}:
        return f"{out / EPISODES} holds {', '.join(sorted(envs - {env}))} episodes, not --env {env}"
    models = {r.get("model") for r in recs}
    if models - {model}:
        return f"{out / EPISODES} holds episodes of model(s) {sorted(map(str, models - {model}))}, not {model!r}"
    return None


def run(a, log=print) -> int:
    out = Path(a.out).absolute()
    seeds = list(range(a.seed, a.seed + a.n))
    if a.dry_run:
        return dry_run(a, out, log)
    if not Path(a.config_dir).is_dir():
        log(f"--config-dir {a.config_dir} does not exist. Log in there once first: "
            f"CLAUDE_CONFIG_DIR={a.config_dir} claude   (then /login)")
        return 2
    if shutil.which(a.claude_bin) is None:
        log(f"claude executable not found: {a.claude_bin}")
        return 2
    clash = settings_clash(out, a.model, a.effort, a.env, a.styles)
    if clash:
        log(f"refusing to run: {clash}. Use a new --out folder so two settings never mix in one results file.")
        return 2
    out.mkdir(parents=True, exist_ok=True)
    _write_config(out, {
        "env": a.env, "model": a.model, "effort": a.effort, "harness": "claude_code_headless",
        **({"styles": list(a.styles) if a.styles else None} if a.env == "styles" else {}),
        "claude_bin": a.claude_bin,
        "config_dir": str(a.config_dir), "server_python": a.server_python, "server_script": str(SERVER_SCRIPT),
        "seeds": [seeds[0], seeds[-1]] if seeds else [], "n": len(seeds), "workers": a.workers,
        "max_turns": a.max_turns, "episode_timeout": a.episode_timeout, "deadline_minutes": a.deadline_minutes,
        "harness_note": not a.no_harness_note,
        "command_template": build_command(a.claude_bin, "<kickoff>", a.model, Path("<workdir>/mcp_config.json"),
                                          Path("<workdir>/system_prompt.txt"), a.max_turns, a.effort),
        "env_removed": list(REMOVED_ENV[:-1]) + [p + "*" for p in REMOVED_PREFIXES],
    })
    have = latest_by_seed(load_records(out))
    skip = {sd for sd, r in have.items() if not (a.retry_errors and r.get("status") == "error")}
    todo = [sd for sd in seeds if sd not in skip]
    log(f"{len(seeds)} seeds requested, {len(seeds) - len(todo)} already in {out / EPISODES}, {len(todo)} to run")
    deadline = time.monotonic() + 60 * a.deadline_minutes if a.deadline_minutes is not None else None
    stop_file = out / STOP
    abort = threading.Event()
    state = {"gate_passed": False, "stopped": None, "abort_msg": None, "rc": 0}
    lock = threading.Lock()

    def can_start():
        if abort.is_set():
            return False
        if deadline is not None and time.monotonic() >= deadline:
            state["stopped"] = state["stopped"] or "deadline"
            return False
        if stop_file.exists():
            state["stopped"] = state["stopped"] or "STOP file"
            return False
        return True

    written = errors = 0
    it = iter(todo)
    with open(out / EPISODES, "a") as f, ThreadPoolExecutor(max_workers=max(1, a.workers)) as ex:
        inflight = {}
        exhausted = False
        while True:
            limit = max(1, a.workers) if state["gate_passed"] else 1  # the first episode runs alone
            while not exhausted and len(inflight) < limit and can_start():
                sd = next(it, None)
                if sd is None:
                    exhausted = True
                    break
                inflight[ex.submit(run_one, sd, a, out, abort)] = sd
            if not inflight:
                break
            done, _ = wait(set(inflight), return_when=FIRST_COMPLETED)
            for fut in done:
                sd = inflight.pop(fut)
                try:
                    res = fut.result()
                except Exception as e:  # a driver bug: record it, never crash the run
                    res = {"record": {"seed": sd, "model": a.model, "status": "error", "score": None,
                                      "outcome": "error", "error": f"driver failure: {type(e).__name__}: {e}"},
                           "fatal": None, "gate": {"clean": False, "problems": [], "facts": None}}
                rec = res["record"]
                if rec is None:
                    log(f"  seed {sd}: killed by the run stop, not written (will run on resume)")
                    continue
                f.write(json.dumps(rec, default=repr) + "\n")
                f.flush()
                written += 1
                errors += rec.get("status") == "error"
                sc = rec.get("score")
                extra = f", {rec.get('abandon_reason') or rec.get('error_reason') or ''}".rstrip(", ")
                log(f"  {written}/{len(todo)} written (last: seed {sd}, {rec.get('outcome')}{extra}, "
                    f"score {'n/a' if sc is None else f'{sc:.3f}'}, {rec.get('wall_time_s', 0):.0f}s)")
                gate = res["gate"]
                with lock:
                    if res["fatal"] and not abort.is_set():
                        abort.set()
                        state["stopped"] = "auth or usage-limit error"
                        state["abort_msg"] = (f"STOPPING THE RUN: auth or usage-limit error on seed {sd}: {res['fatal']}"
                                              f"\n  (log in again with CLAUDE_CONFIG_DIR={a.config_dir} claude, or "
                                              f"wait for the limit to reset, then rerun the same command to resume)")
                        state["rc"] = 3
                        log(state["abort_msg"])
                    elif not state["gate_passed"] and gate.get("facts") is not None and not gate["clean"] \
                            and not abort.is_set():
                        abort.set()
                        state["stopped"] = "unclean harness on the first episode"
                        state["abort_msg"] = ("ABORTING THE RUN: the first episode's harness is not clean "
                                              f"(seed {sd}). Found:\n" +
                                              "\n".join(f"  - {p}" for p in gate["problems"]) +
                                              f"\n  init facts: {json.dumps(gate['facts'])}")
                        state["rc"] = 4
                        _update_config(out, harness_init_unclean=gate)
                        log(state["abort_msg"])
                    elif gate.get("clean") and not state["gate_passed"]:
                        state["gate_passed"] = True
                        _update_config(out, harness_init={**gate["facts"], "tolerated": gate["tolerated"],
                                                          "notes": gate["notes"]})
                        if gate["tolerated"]:
                            log(f"  harness note: tolerated built-in tool(s) present: {', '.join(gate['tolerated'])}")
            if (state["stopped"] or exhausted) and not inflight:
                break
    if state["stopped"]:
        log(f"stopped starting new episodes ({state['stopped']}); {len(todo) - written} seeds not run")
    log(f"done: {written} episodes written ({errors} errors) to {out / EPISODES}")
    if state["rc"]:
        return state["rc"]
    return 0 if errors == 0 else 1


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--model", required=True, help="full model id, e.g. claude-haiku-5-5 (checked against the init event)")
    ap.add_argument("--n", type=int, default=5)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", required=True, help="run folder, e.g. runs/claude-haiku-pilot")
    ap.add_argument("--config-dir", required=True,
                    help="CLAUDE_CONFIG_DIR for every claude process (log in there once, separately)")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--effort", choices=("low", "medium", "high", "xhigh", "max"), default=None,
                    help="passed to claude as --effort <level>; when absent no flag is passed (Claude Code's default)")
    ap.add_argument("--env", choices=ENVS, default="one-deal", help="environment (default one-deal)")
    ap.add_argument("--styles", default=None, metavar="A,B,C",
                    help="(--env styles) draw the brand's style only from these (default all five); a resume with "
                         "another value is refused")
    ap.add_argument("--max-turns", type=int, default=None,
                    help=f"default {DEFAULT_MAX_TURNS['one-deal']} (one-deal), {DEFAULT_MAX_TURNS['shelf']} (shelf), "
                         f"{DEFAULT_MAX_TURNS['season']} (season)")
    ap.add_argument("--episode-timeout", type=float, default=None,
                    help=f"seconds per episode; default {DEFAULT_EPISODE_TIMEOUT['one-deal']:g} (one-deal), "
                         f"{DEFAULT_EPISODE_TIMEOUT['shelf']:g} (shelf), {DEFAULT_EPISODE_TIMEOUT['season']:g} (season)")
    ap.add_argument("--deadline-minutes", type=float, default=120.0)
    ap.add_argument("--claude-bin", default="claude")
    ap.add_argument("--server-python", default=None,
                    help="Python with the mcp SDK that runs the MCP server (default: the project .venv)")
    ap.add_argument("--retry-errors", action="store_true", help="re-run seeds whose last record is an error")
    ap.add_argument("--no-harness-note", action="store_true",
                    help="do not append the short 'how this session works' paragraph to the system prompt")
    ap.add_argument("--dry-run", action="store_true",
                    help="print the exact command and files for --seed without running anything")
    a = ap.parse_args(argv)
    a.config_dir = Path(a.config_dir).expanduser().absolute()
    if a.styles is not None and a.env != "styles":
        ap.error("--styles needs --env styles")
    try:
        a.styles = parse_styles(a.styles)
    except StylesError as e:
        ap.error(str(e))
    a.server_python = a.server_python or default_server_python()
    if a.max_turns is None:
        a.max_turns = DEFAULT_MAX_TURNS[a.env]
    if a.episode_timeout is None:
        a.episode_timeout = DEFAULT_EPISODE_TIMEOUT[a.env]
    return a


def main(argv=None) -> int:
    a = parse_args(argv)
    if a.config_dir == (Path.home() / ".claude").absolute():
        print("warning: --config-dir is the machine's normal ~/.claude; use a separate directory", file=sys.stderr)
    return run(a)


if __name__ == "__main__":
    sys.exit(main())
