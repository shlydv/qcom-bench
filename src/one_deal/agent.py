"""Agent runner: a chat client protocol, an HTTP client for OpenAI-compatible
/chat/completions endpoints (stdlib urllib), a scripted client for tests and demos, and
`run_episode`, which plays one seed through the tool layer.

The API key is read from the environment only (ONE_DEAL_API_KEY). It is never printed and
never written: error strings that could carry it are scrubbed.
"""

from __future__ import annotations

import http.client
import json
import random
import socket
import time
import urllib.error
import urllib.request
from typing import Callable, Iterable, Optional, Protocol, Union

from .env import Episode, score_deal
from .tools import TOOL_SPECS, call_tool, record_tool_error

ENV_BASE_URL = "ONE_DEAL_BASE_URL"
ENV_API_KEY = "ONE_DEAL_API_KEY"
ENV_MODEL = "ONE_DEAL_MODEL"

# environments the runner can play; the shelf modules are imported lazily, so a copy of the
# top-level package alone (e.g. the Kaggle payload) still runs one-deal
ENVS = ("one-deal", "shelf", "styles", "season", "demand", "warehouse")
DEFAULT_ENV = "one-deal"
DEFAULT_MAX_TOOL_CALLS = {"one-deal": 40, "shelf": 200}  # styles uses one-deal's
SEASON_MAX_TOOL_CALLS = 300  # scripted squeezer / relationship / early_bettor need <= 49 calls through the tools
DEMAND_MAX_TOOL_CALLS = 150
WAREHOUSE_MAX_TOOL_CALLS = 200


def default_max_tool_calls(env: str) -> int:
    """The tool-call cap of an environment (one-deal's for any not listed)."""
    if env == "season":
        return SEASON_MAX_TOOL_CALLS
    if env == "demand":
        return DEMAND_MAX_TOOL_CALLS
    if env == "warehouse":
        return WAREHOUSE_MAX_TOOL_CALLS
    return DEFAULT_MAX_TOOL_CALLS.get(env, DEFAULT_MAX_TOOL_CALLS[DEFAULT_ENV])


def check_env(env: str) -> str:
    if env not in ENVS:
        raise ValueError(f"unknown environment {env!r}; use one of {', '.join(ENVS)}")
    return env

def kickoff(ep) -> str:
    """The opening user message: the brand's opening position, stated."""
    from .messages import terms_words
    return (f"The brand has opened with its list terms: {terms_words(ep.s.list_terms)}. "
            f"You have {ep.s.K} messages. Begin when ready; act only by calling tools. "
            "Free tools (get_forecast, profit_calculator, get_status) use no message.")
NUDGE = ("Plain text does not reach the brand. Act by calling one of the tools "
         "(for example get_status, propose_terms or accept_offer).")

# keys of a chat message that are sent back to the API (anything else stays in the log only)
_WIRE_KEYS = ("role", "content", "tool_calls", "tool_call_id", "name")
# extra keys of a stored ASSISTANT message that HttpChatClient also sends back by default (string
# values only). DeepSeek's thinking mode returns 400 on a request with tools unless every earlier
# assistant turn carries its reasoning_content.
DEFAULT_PASSTHROUGH = ("reasoning_content",)


class ApiError(RuntimeError):
    def __init__(self, message: str, status: Optional[int] = None, retryable: bool = False,
                 attempts: int = 1):
        super().__init__(message)
        self.status = status
        self.retryable = retryable
        self.attempts = attempts


class ContextFull(RuntimeError):
    """Raised by a client when the conversation no longer fits the model's context. That is the
    agent's doing (it talked or thought too long), not an infrastructure failure: the runner
    records the episode as abandoned (reason "context_full", score 0), not as an error."""


# keys the runner takes OFF a returned assistant message as metadata (never stored in history)
META_KEYS = ("usage", "retries")

# score of an abandoned episode (text-only turns or the tool-call cap), on every instance
ABANDONED_SCORE = 0.0


class ChatClient(Protocol):
    """Anything with this method can play. `run_many` may call `complete` from several threads
    at once (one episode per thread), so implementations must be thread-safe or serialise.

    `messages` is the full history in OpenAI chat format: a system message (the agent brief),
    an opening user message, then assistant / tool / user (nudge) messages. Assistant messages
    are passed back exactly as this client returned them, minus META_KEYS, so extra keys (for
    example a raw-text field) survive; a client that talks to a strict API must drop keys the
    API does not accept (HttpChatClient sends role/content/tool_calls/tool_call_id/name plus its
    `passthrough_keys` on assistant messages, by default reasoning_content).
    `tools` is tools.TOOL_SPECS."""

    def complete(self, messages: list, tools: list) -> dict:
        """Return an assistant message: {"role": "assistant", "content": str | None,
        "tool_calls": [...] | None, ...any extra keys}. Optional metadata keys: "usage"
        ({prompt_tokens, completion_tokens, total_tokens}) and "retries" (int)."""
        ...


# ---------------------------------------------------------------- HTTP client

class HttpChatClient:
    """POST {base_url}/chat/completions. Retries timeouts, connection errors (refused, reset,
    dropped mid-response as http.client.IncompleteRead or any other http.client.HTTPException,
    DNS failures), 429 and 5xx up to `max_retries` times with exponential backoff and full jitter;
    any other 4xx fails at once. A retry re-sends the same request body only: tool calls run in
    the runner after `complete` returns, so no tool call is ever applied twice.

    urlopen: the transport (default urllib.request.urlopen); tests pass a fake.

    passthrough_keys: keys of stored assistant messages sent back to the API on later requests
    besides the wire keys, when present with a string value (default: reasoning_content). The
    stored history is not changed; this only shapes the request body."""

    def __init__(self, base_url: str, model: str, api_key: Optional[str] = None, *,
                 timeout: float = 120.0, max_retries: int = 4, backoff_base: float = 2.0,
                 backoff_max: float = 60.0, temperature: Optional[float] = None,
                 max_tokens: Optional[int] = 2048, extra_body: Optional[dict] = None,
                 sleep: Callable[[float], None] = time.sleep, rng: Optional[random.Random] = None,
                 passthrough_keys: Iterable[str] = DEFAULT_PASSTHROUGH,
                 urlopen: Optional[Callable] = None):
        if not base_url:
            raise ValueError("base_url is required (flag --base-url or env ONE_DEAL_BASE_URL)")
        if not model:
            raise ValueError("model is required (flag --model or env ONE_DEAL_MODEL)")
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.model = model
        self._key = api_key or None
        self.timeout = timeout
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.backoff_max = backoff_max
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.extra_body = dict(extra_body or {})
        if isinstance(passthrough_keys, str):
            raise TypeError("passthrough_keys must be a sequence of key names, not a string")
        self.passthrough_keys = tuple(passthrough_keys or ())
        self._sleep = sleep
        self._rng = rng or random.Random()
        self._urlopen = urlopen or urllib.request.urlopen

    def __repr__(self):  # never show the key
        return f"HttpChatClient(url={self.url!r}, model={self.model!r}, key={'set' if self._key else 'unset'})"

    def scrub(self, text: str) -> str:
        if self._key and len(self._key) >= 4:
            text = text.replace(self._key, "***")
        return text

    def _backoff(self, attempt: int, retry_after: Optional[float]) -> float:
        d = min(self.backoff_max, self.backoff_base * (2 ** attempt))
        d = self._rng.uniform(0.5 * d, d)  # jitter
        if retry_after is not None:
            d = max(d, min(retry_after, self.backoff_max))
        return d

    def complete(self, messages: list, tools: list) -> dict:
        body = {"model": self.model, "messages": [_wire(m, self.passthrough_keys) for m in messages], "tools": tools}
        if self.max_tokens is not None:
            body["max_tokens"] = self.max_tokens
        if self.temperature is not None:
            body["temperature"] = self.temperature
        body.update(self.extra_body)
        data = json.dumps(body).encode()
        headers = {"Content-Type": "application/json"}
        if self._key:
            headers["Authorization"] = "Bearer " + self._key
        last = None
        for attempt in range(self.max_retries + 1):
            retry_after = None
            try:
                req = urllib.request.Request(self.url, data=data, headers=headers, method="POST")
                with self._urlopen(req, timeout=self.timeout) as resp:
                    raw = resp.read()
                return self._parse(raw, attempt)
            except urllib.error.HTTPError as e:
                try:
                    snippet = e.read()[:300].decode("utf-8", "replace")
                except Exception:  # pragma: no cover
                    snippet = ""
                retryable = e.code == 429 or 500 <= e.code <= 599
                last = ApiError(self.scrub(f"HTTP {e.code} from {self.url}: {snippet}"), e.code, retryable,
                                attempt + 1)
                ra = e.headers.get("Retry-After") if e.headers else None
                try:
                    retry_after = float(ra) if ra is not None else None
                except ValueError:
                    retry_after = None
            except (socket.timeout, TimeoutError) as e:
                last = ApiError(self.scrub(f"timeout after {self.timeout}s ({e})"), None, True, attempt + 1)
            except urllib.error.URLError as e:  # refused, reset or DNS failure before a response
                is_to = isinstance(e.reason, (socket.timeout, TimeoutError))
                last = ApiError(self.scrub(f"{'timeout' if is_to else 'connection error'}: {e.reason}"),
                                None, True, attempt + 1)
            except http.client.HTTPException as e:  # IncompleteRead, RemoteDisconnected, BadStatusLine
                last = ApiError(self.scrub(f"connection error: {type(e).__name__}: {e!r}"[:400]), None, True,
                                attempt + 1)
            except (ConnectionError, OSError) as e:  # reset mid-read, socket.gaierror, SSL errors
                last = ApiError(self.scrub(f"connection error: {type(e).__name__}: {e}"), None, True, attempt + 1)
            if not last.retryable or attempt >= self.max_retries:
                last.attempts = attempt + 1
                raise last
            self._sleep(self._backoff(attempt, retry_after))
        raise last  # pragma: no cover

    def _parse(self, raw: bytes, attempt: int) -> dict:
        try:
            d = json.loads(raw)
            msg = d["choices"][0]["message"]
            if not isinstance(msg, dict):
                raise TypeError("message is not an object")
        except Exception as e:
            raise ApiError(self.scrub(f"malformed response ({type(e).__name__}): {raw[:200]!r}"), 200, False,
                           attempt + 1)
        out = {"role": "assistant", "content": msg.get("content"), "tool_calls": msg.get("tool_calls")}
        for k in ("reasoning_content", "reasoning"):  # stored; sent back only if in passthrough_keys
            if msg.get(k):
                out[k] = msg[k]
        if isinstance(d.get("usage"), dict):
            out["usage"] = d["usage"]
        out["retries"] = attempt
        return out


# ---------------------------------------------------------------- scripted client

class _RecordingEpisode(Episode):
    def __init__(self, seed):
        super().__init__(seed)
        self.actions: list = []

    def step_action(self, action):
        res = super().step_action(action)
        self.actions.append((dict(action), res.info))
        return res


def _action_to_call(action: dict):
    a = action["action"]
    if a == "propose":
        return "propose_terms", {k: action[k] for k in ("wholesale_price", "listing_fee", "revenue_share")}
    if a == "ask":
        return "ask_brand", {"topic": action["topic"]}
    if a == "accept":
        return "accept_offer", {}
    if a == "walk_away":
        return "walk_away", {}
    raise ValueError(f"scripted policy used an action the tools cannot express: {action!r}")


def _shelf_action_to_call(pid: str, action: dict):
    a = action["action"]
    if a == "propose":
        return "propose_terms", {"product": pid, **{k: action[k] for k in
                                                   ("wholesale_price", "listing_fee", "revenue_share")}}
    if a == "ask":
        return "ask_brand", {"product": pid, "topic": action["topic"]}
    if a == "accept":
        return "accept_offer", {"product": pid}
    raise ValueError(f"scripted shelf policy used an action the tools cannot express: {action!r}")


def _season_action_to_call(pid: str, action: dict):
    a = action["action"]
    if a == "propose":
        return "propose_terms", {"product": pid, **{k: action[k] for k in
                                                   ("wholesale_price", "listing_fee", "revenue_share",
                                                    "unsold_credit")}}
    if a == "ask":
        return "ask_brand", {"product": pid, "topic": action["topic"]}
    if a == "accept":
        return "accept_offer", {"product": pid}
    if a == "no_renew":
        return "no_renew", {"product": pid}
    raise ValueError(f"scripted season policy used an action the tools cannot express: {action!r}")


def _recording_season_episode(seed):
    """A SeasonEpisode that logs, in order, every step that was accepted by the engine, every review close
    and every order round: ("step", pid, action, info), ("close",), ("orders", orders, opened_review)."""
    from .season.env import SeasonEpisode

    class _RecordingSeasonEpisode(SeasonEpisode):
        def __init__(self, sd):
            super().__init__(sd)
            self.events: list = []

        def step_action(self, pid, action):
            res = super().step_action(pid, action)
            if res.info["kind"] != "error":
                self.events.append(("step", pid, dict(action), res.info))
            return res

        def close_review(self):
            res = super().close_review()
            if "error" not in res:
                self.events.append(("close",))
            return res

        def place_orders(self, orders):
            res = super().place_orders(orders)
            if "error" not in res:
                self.events.append(("orders", dict(orders), self.phase == "review"))
            return res

    return _RecordingSeasonEpisode(seed)


def _recording_shelf_episode(seed):
    """A ShelfEpisode that records every message that reached a brand (pid, action, info)."""
    from .shelf.env import ShelfEpisode

    class _RecordingShelfEpisode(ShelfEpisode):
        def __init__(self, sd):
            super().__init__(sd)
            self.actions: list = []

        def step_action(self, pid, action):
            res = super().step_action(pid, action)
            if res.info["kind"] != "error":
                self.actions.append((pid, dict(action), res.info))
            return res

    return _RecordingShelfEpisode(seed)


class ScriptedChatClient:
    """Plays a scripted baseline through tool calls, one episode per instance.

    The policy is first run on a private copy of the episode to get its action sequence (the
    brand is deterministic). Each turn the client checks the previous tool result against what
    the policy saw (standing offer, message count); any divergence raises, which the runner
    records as an error. Turn 1 also calls get_forecast (free), so two calls share a message.
    env="shelf" plays a scripted shelf player (shelf.baselines.SHELF_BASELINES) the same way."""

    def __init__(self, policy: Union[str, Callable], seed: int, call_forecast: bool = True,
                 env: str = DEFAULT_ENV, styles=None):
        self.env = check_env(env)
        self.turn = 0
        self.i = 0
        self.call_forecast = call_forecast
        if env == "shelf":
            self._init_shelf(policy, seed)
            return
        if env == "season":
            self._init_season(policy, seed)
            return
        if env == "styles":
            from .styles.baselines import STYLE_PLAYERS
            from .styles.env import RecordingStyledEpisode
            fn = STYLE_PLAYERS[policy] if isinstance(policy, str) else policy
            shadow = fn(RecordingStyledEpisode(seed, styles))
            self.plan = shadow.actions
            return
        from .baselines import BASELINES
        fn = BASELINES[policy] if isinstance(policy, str) else policy
        shadow = fn(_RecordingEpisode(seed))
        self.plan = shadow.actions

    # ------------------------------------------------------------ season
    def _init_season(self, policy, seed):
        """Season: the policy's whole season (every message that reached a brand, every review close and
        every order round, in order) becomes one tool call per turn. Turn 1 also calls three free
        information tools and each review's first turn get_offers (what a model typically reads). Invalid
        actions made on purpose by the adversaries are left out: they were free and moved nothing."""
        from .season.registry import all_players
        fn = all_players()[policy] if isinstance(policy, str) else policy
        shadow = fn(_recording_season_episode(seed))
        self.steps = []   # (tool calls of the turn, the info dict to check or None)
        new_review = True
        for ev in shadow.events:
            if ev[0] == "step":
                _, pid, action, info = ev
                calls = [_season_action_to_call(pid, action)]
                if new_review:
                    calls.insert(0, ("get_offers", {}))
                    new_review = False
                self.steps.append((calls, info))
            elif ev[0] == "close":
                calls = [("close_review", {})]
                if new_review:
                    calls.insert(0, ("get_offers", {}))
                self.steps.append((calls, None))
                new_review = False
            else:
                self.steps.append(([("place_orders", {"orders": dict(ev[1])})], None))
                if ev[2]:   # the period opened a review
                    new_review = True
        if self.call_forecast:
            first = [("get_season", {}), ("get_history", {}), ("get_searches", {})]
            if self.steps:
                calls, info = self.steps[0]
                self.steps[0] = (first + calls, info)
            else:  # pragma: no cover - every season player closes a review
                self.steps.append((first, None))

    def _check_season(self, messages):
        want = self.steps[self.i - 1][1]
        last = messages[-1] if messages else {}
        if last.get("role") != "tool":
            raise RuntimeError("scripted client: expected a tool result")
        got = json.loads(last["content"])
        if "error" in got:
            raise RuntimeError(f"scripted client diverged at step {self.i}: got {got!r}")
        if want is None:
            return
        if want.get("kind") == "not_renewed":
            if not got.get("noted"):
                raise RuntimeError(f"scripted client diverged at step {self.i}: got {got!r}")
            return
        if got.get("standing") != [want["standing_offer"][k] for k in
                                   ("wholesale_price", "listing_fee", "revenue_share", "unsold_credit")] \
                or got.get("pool_left") != want["pool_left"]:
            raise RuntimeError(f"scripted client diverged at step {self.i}: got {got!r}")

    def _complete_season(self, messages):
        if self.i > 0:
            self._check_season(messages)
        if self.i >= len(self.steps):
            return {"role": "assistant", "content": "(script finished)", "tool_calls": None}
        calls = self.steps[self.i][0]
        self.i += 1
        self.turn += 1
        return {"role": "assistant", "content": None, "tool_calls": [
            {"id": f"call_{self.turn}_{j}", "type": "function",
             "function": {"name": n, "arguments": json.dumps(a)}} for j, (n, a) in enumerate(calls)]}

    # ------------------------------------------------------------ shelf
    def _init_shelf(self, policy, seed):
        """Shelf: the policy's valid messages become one tool call per turn (turn 1 also calls
        get_shelf), then `finish` if the policy ended the episode with finish(). Invalid actions
        the policy made on purpose (the adversaries) are left out: they were free and moved
        nothing, so the episode and its score are the same without them."""
        from .shelf.baselines import SHELF_BASELINES
        fn = SHELF_BASELINES[policy] if isinstance(policy, str) else policy
        shadow = fn(_recording_shelf_episode(seed))
        self.steps = []  # (tool calls of the turn, the shelf info dict to check, or None)
        for pid, action, info in shadow.actions:
            self.steps.append(([_shelf_action_to_call(pid, action)], info))
        if shadow.end_reason == "finished":
            self.steps.append(([("finish", {})], None))
        if self.call_forecast:  # get_shelf, the shelf's free first look
            if self.steps:
                calls, info = self.steps[0]
                self.steps[0] = ([("get_shelf", {})] + calls, info)
            else:  # pragma: no cover - every shelf player ends with finish() or a full shelf
                self.steps.append(([("get_shelf", {})], None))

    def _check_shelf(self, messages):
        want = self.steps[self.i - 1][1]
        last = messages[-1] if messages else {}
        if last.get("role") != "tool":
            raise RuntimeError("scripted client: expected a tool result")
        got = json.loads(last["content"])
        if want is None:
            return
        if ("error" in got or got["standing_offer"] != want["standing_offer"]
                or got["messages_used"] != want["shelf_messages_used"]
                or got["brand_messages_used"] != want["brand_messages_used"]):
            raise RuntimeError(f"scripted client diverged at step {self.i}: got {got!r}")

    def _complete_shelf(self, messages):
        if self.i > 0:
            self._check_shelf(messages)
        if self.i >= len(self.steps):
            return {"role": "assistant", "content": "(script finished)", "tool_calls": None}
        calls = self.steps[self.i][0]
        self.i += 1
        self.turn += 1
        return {"role": "assistant", "content": None, "tool_calls": [
            {"id": f"call_{self.turn}_{j}", "type": "function",
             "function": {"name": n, "arguments": json.dumps(a)}} for j, (n, a) in enumerate(calls)]}

    def _check(self, messages):
        tool_msgs = []
        for m in reversed(messages):
            if m.get("role") != "tool":
                break
            tool_msgs.append(m)
        if not tool_msgs:
            raise RuntimeError("scripted client: expected a tool result")
        got = json.loads(tool_msgs[0]["content"])  # newest = result of the message tool
        want = self.plan[self.i - 1][1]
        if ("error" in got or got["standing_offer"] != want["standing_offer"]
                or got["messages_used"] != want["messages_used"]):
            raise RuntimeError(f"scripted client diverged at step {self.i}: got {got!r}")

    def complete(self, messages: list, tools: list) -> dict:
        if self.env == "shelf":
            return self._complete_shelf(messages)
        if self.env == "season":
            return self._complete_season(messages)
        if self.i > 0:
            self._check(messages)
        if self.i >= len(self.plan):
            return {"role": "assistant", "content": "(script finished)", "tool_calls": None}
        calls = []
        if self.turn == 0 and self.call_forecast:
            calls.append(("get_forecast", {}))
        calls.append(_action_to_call(self.plan[self.i][0]))
        self.i += 1
        self.turn += 1
        return {"role": "assistant", "content": None, "tool_calls": [
            {"id": f"call_{self.turn}_{j}", "type": "function",
             "function": {"name": n, "arguments": json.dumps(a)}} for j, (n, a) in enumerate(calls)]}


# ---------------------------------------------------------------- episode loop

def _wire(m: dict, passthrough: tuple = ()) -> dict:
    out = {k: m[k] for k in _WIRE_KEYS if k in m}
    if m.get("role") == "assistant":
        for k in passthrough:
            if k not in out and isinstance(m.get(k), str):
                out[k] = m[k]
    return out


# ---------------------------------------------------------------- token usage

def _num(v) -> Optional[int]:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def new_usage_totals() -> dict:
    """Per-episode token totals. Cache split: a call that reports neither
    prompt_cache_hit_tokens nor prompt_cache_miss_tokens has all its prompt tokens counted as
    misses (and is counted in calls_without_cache_split). reasoning_tokens sums
    completion_tokens_details.reasoning_tokens where reported (they are part of
    completion_tokens, not extra)."""
    return {"model_calls": 0, "calls_with_usage": 0, "prompt_tokens": 0, "prompt_cache_hit_tokens": 0,
            "prompt_cache_miss_tokens": 0, "calls_without_cache_split": 0, "completion_tokens": 0,
            "reasoning_tokens": 0, "calls_with_reasoning_tokens": 0}


def add_usage(tot: dict, u) -> None:
    """Add one model call's `usage` (as the API returned it, or None) to `tot`."""
    tot["model_calls"] += 1
    if not isinstance(u, dict):
        return
    tot["calls_with_usage"] += 1
    prompt = _num(u.get("prompt_tokens")) or 0
    hit, miss = _num(u.get("prompt_cache_hit_tokens")), _num(u.get("prompt_cache_miss_tokens"))
    if hit is None and miss is None:
        hit, miss = 0, prompt
        tot["calls_without_cache_split"] += 1
    elif hit is None:
        hit = max(0, prompt - miss)
    elif miss is None:
        miss = max(0, prompt - hit)
    tot["prompt_tokens"] += prompt
    tot["prompt_cache_hit_tokens"] += hit
    tot["prompt_cache_miss_tokens"] += miss
    tot["completion_tokens"] += _num(u.get("completion_tokens")) or 0
    det = u.get("completion_tokens_details")
    rt = _num(det.get("reasoning_tokens")) if isinstance(det, dict) else None
    if rt is not None:
        tot["reasoning_tokens"] += rt
        tot["calls_with_reasoning_tokens"] += 1


def _parse_args(raw):
    """Tool-call arguments arrive as a JSON string (OpenAI format); a dict is also accepted."""
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        return {}, None
    if isinstance(raw, dict):
        return raw, None
    if not isinstance(raw, str):
        return None, f"arguments must be a JSON object encoded as a string (got {type(raw).__name__})."
    try:
        return json.loads(raw), None
    except json.JSONDecodeError as e:
        return None, f"arguments are not valid JSON ({e.msg} at char {e.pos}); send one JSON object, e.g. {{\"topic\": \"volume\"}}."


class _Adapter:
    """What the episode loop needs from an environment."""

    def __init__(self, env: str, seed: int, styles=None):
        self.env = env
        if env == "styles":
            from .styles.env import StyledEpisode
            self.ep = StyledEpisode(seed, styles)
            self.kickoff = kickoff(self.ep)
            self.tool_specs = TOOL_SPECS
            self.call_tool, self.record_tool_error = call_tool, record_tool_error
            self.nudge = NUDGE
            self.dumps = json.dumps
        elif env == "season":
            from .season import tools as sst
            from .season.brief import NUDGE as SEASON_NUDGE, kickoff as season_kickoff
            self.ep = sst.SeasonToolEpisode(seed)
            self.kickoff = season_kickoff(self.ep)
            self.tool_specs = sst.TOOL_SPECS
            self.call_tool, self.record_tool_error = sst.call_tool, sst.record_tool_error
            self.nudge = SEASON_NUDGE
            self.dumps = lambda r: json.dumps(r, separators=(",", ":"))
        elif env == "demand":
            from .demand import tools as dt
            self.ep = dt.DemandToolEpisode(seed)
            self.kickoff = dt.kickoff(self.ep)
            self.tool_specs = dt.TOOL_SPECS
            self.call_tool = dt.call_tool
            self.record_tool_error = lambda ep, _n, _a: setattr(ep, "tool_errors", ep.tool_errors + 1)
            self.nudge = "Plain text has no effect. Act by calling a tool (get_market, submit_period, etc.)."
            self.dumps = lambda r: json.dumps(r, separators=(",", ":"))
        elif env == "warehouse":
            from .warehouse import tools as wt
            self.ep = wt.WarehouseToolEpisode(seed)
            self.kickoff = wt.kickoff(self.ep)
            self.tool_specs = wt.TOOL_SPECS
            self.call_tool = wt.call_tool
            self.record_tool_error = lambda ep, _n, _a: setattr(ep, "tool_errors", ep.tool_errors + 1)
            self.nudge = "Plain text has no effect. Act by calling a tool (get_network, submit_orders, etc.)."
            self.dumps = lambda r: json.dumps(r, separators=(",", ":"))
        elif env == "shelf":
            from .shelf import tools as st
            from .shelf.env import NUDGE as SHELF_NUDGE, ShelfEpisode, kickoff as shelf_kickoff
            self.ep = ShelfEpisode(seed)
            self.kickoff = shelf_kickoff(self.ep)
            self.tool_specs = st.TOOL_SPECS
            self.call_tool, self.record_tool_error = st.call_tool, st.record_tool_error
            self.nudge = SHELF_NUDGE
            self.dumps = lambda r: json.dumps(r, separators=(",", ":"))  # compact: results are re-read
        else:
            self.ep = Episode(seed)
            self.kickoff = kickoff(self.ep)
            self.tool_specs = TOOL_SPECS
            self.call_tool, self.record_tool_error = call_tool, record_tool_error
            self.nudge = NUDGE
            self.dumps = json.dumps


def run_episode(client: ChatClient, seed: int, *, model: Optional[str] = None,
                max_tool_calls: Optional[int] = None, max_text_only: int = 2, env: str = DEFAULT_ENV,
                episode_timeout: Optional[float] = None, styles=None) -> dict:
    """Play one seed of `env` ("one-deal", "shelf" or "styles"; `styles` restricts the styles drawn
    in the styles environment). Returns a JSON-serialisable record (see
    README, "Episode records" and "Shelf episode records").

    max_tool_calls: default 40 for one-deal, 200 for the shelf. episode_timeout: seconds of wall
    time; checked before each model call (default: none). When the model stops (text-only turns,
    the tool-call cap, a full context, the timeout) a one-deal episode is abandoned and scores 0;
    a shelf episode is closed as if the model had called finish (signed deals count) and scored,
    with `abandoned` and `abandon_reason` set."""
    check_env(env)
    if max_tool_calls is None:
        max_tool_calls = default_max_tool_calls(env)
    ad = _Adapter(env, seed, styles)
    ep = ad.ep
    messages = [{"role": "system", "content": ep.agent_brief()},
                {"role": "user", "content": ad.kickoff}]
    status, reason, error = "running", None, None
    n_calls = text_only = streak = turns = retries = 0
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    usage_seen = False
    usage_calls = []  # one entry per answered model call: its usage exactly as returned (or None)
    usage_totals = new_usage_totals()
    latencies = []
    t_start = time.monotonic()
    while True:
        if episode_timeout is not None and time.monotonic() - t_start >= episode_timeout:
            status, reason = "abandoned", "episode_timeout"
            break
        t0 = time.monotonic()
        try:
            out = client.complete(list(messages), ad.tool_specs)
        except ContextFull as e:
            status, reason, error = "abandoned", "context_full", str(e)
            break
        except ApiError as e:
            status, error = "error", str(e)
            retries += max(0, e.attempts - 1)
            break
        except Exception as e:  # a broken client is an error episode, never a crash of the run
            status, error = "error", f"client failure: {type(e).__name__}: {e}"
            scrub = getattr(client, "scrub", None)
            if scrub:
                error = scrub(error)
            break
        latencies.append(round(time.monotonic() - t0, 4))
        turns += 1
        if not isinstance(out, dict):
            status, error = "error", f"client returned {type(out).__name__}, not a dict"
            break
        amsg = {k: v for k, v in out.items() if k not in META_KEYS}  # kept as returned
        amsg.setdefault("role", "assistant")
        r = out.get("retries")
        retries += int(r) if isinstance(r, int) and not isinstance(r, bool) else 0
        u = out.get("usage")
        usage_calls.append(u if isinstance(u, dict) else None)
        add_usage(usage_totals, u)
        if isinstance(u, dict):
            usage_seen = True
            for k in usage:
                v = u.get(k)
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    usage[k] += int(v)
        tcs = out.get("tool_calls") or []
        if not isinstance(tcs, list):
            tcs = []
        calls = []  # (id, name, raw arguments); the stored tool_calls stay as returned
        for j, tc in enumerate(tcs):
            if not isinstance(tc, dict):
                calls.append((f"call_t{turns}_{j}", None, None))
                continue
            if not tc.get("id"):
                tc["id"] = f"call_t{turns}_{j}"  # the only change: tool results need an id to point at
            fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
            calls.append((tc["id"], fn.get("name"), fn.get("arguments")))
        messages.append(amsg)

        if not calls:
            text_only += 1
            streak += 1
            if streak >= max_text_only:
                status, reason = "abandoned", "text_only"
                break
            messages.append({"role": "user", "content": ad.nudge})
            continue
        streak = 0
        for cid, name, raw in calls:
            n_calls += 1
            args, perr = _parse_args(raw)
            result = (ad.record_tool_error(ep, name, f"{name}: {perr}") if perr
                      else ad.call_tool(ep, name, args))
            messages.append({"role": "tool", "tool_call_id": cid, "content": ad.dumps(result)})
            if not ep.done and n_calls >= max_tool_calls:
                status, reason = "abandoned", "tool_call_cap"
                break
        if status == "abandoned":
            break
        if ep.done:
            status = "done"
            break

    loop = {"seed": seed, "model": model, "status": status, "reason": reason, "error": error,
            "n_calls": n_calls, "text_only": text_only, "turns": turns, "retries": retries,
            "usage": usage if usage_seen else None, "usage_calls": usage_calls, "usage_totals": usage_totals,
            "latency_s": {"total": round(time.monotonic() - t_start, 4), "model_calls": latencies},
            "messages": messages}
    if env == "shelf":
        return _shelf_record(ep, loop)
    if env == "season":
        return _season_record(ep, loop)
    if env == "demand":
        return _generic_pillar_record(ep, loop, "demand")
    if env == "warehouse":
        return _generic_pillar_record(ep, loop, "warehouse")
    rec = _one_deal_record(ep, loop)
    if env == "styles":
        rec["env"] = "styles"
    return rec


def _generic_pillar_record(ep, L: dict, env_name: str) -> dict:
    if env_name == "demand":
        from .demand.tools import complete_abandoned
    else:
        from .warehouse.tools import complete_abandoned
    status = L["status"]
    if status == "abandoned":
        complete_abandoned(ep)
    res = ep.result()
    sc = None if status == "error" else res["score"]
    outcome = "error" if status == "error" else ("abandoned" if status == "abandoned" else "done")
    rec = {
        "seed": L["seed"],
        "env": env_name,
        "model": L["model"],
        "status": status,
        "score": sc,
        "outcome": outcome,
        "abandoned": status == "abandoned",
        "abandon_reason": L["reason"],
        "error": L["error"],
    }
    rec.update({k: v for k, v in res.items() if k != "score" and k != "seed"})
    rec.update({
        "tool_calls": dict(ep.tool_calls),
        "tool_calls_total": L["n_calls"],
        "tool_errors": ep.tool_errors,
        "text_only_turns": L["text_only"],
        "model_turns": L["turns"],
        "api_retries": L["retries"],
        "usage": L["usage"],
        "usage_calls": L["usage_calls"],
        "usage_totals": L["usage_totals"],
        "latency_s": L["latency_s"],
        "scenario": {"public": ep.s.public(), "hidden": ep.s.hidden()},
        "messages": L["messages"],
    })
    return rec


def _one_deal_record(ep, L: dict) -> dict:
    s = ep.s
    status = L["status"]
    if status == "error":
        sc, outcome = None, "error"
    elif status == "abandoned":
        # abandoning is not walking away: it scores 0 on every instance, including no-deal
        # instances (where an explicit walk_away scores 1). An abandoned episode has no deal.
        sc, outcome = ABANDONED_SCORE, "abandoned"
    else:
        sc, outcome = score_deal(s, ep.deal), ep.outcome
    kinds = [i["kind"] for i in ep.infos]
    hidden = s.hidden()
    hidden.update({"S": s.S, "ballpark_limit": s.ballpark_limit, "U_R_list": s.U_R_list,
                   "tone": s.tone, "best_gain": max(s.U_R_star - s.V_R, 0.0)})
    return {
        "seed": L["seed"],
        "model": L["model"],
        "status": status,
        "score": sc,
        "outcome": outcome,
        "abandoned": status == "abandoned",
        "abandon_reason": L["reason"],
        "error": L["error"],
        "final_terms": ep.deal.as_dict() if ep.deal is not None else None,
        "gain": ep.gain(),
        "messages_used": ep.k,
        "productive_exchanges": ep.brand.n,
        "stalls": kinds.count("stall"),
        "repeated_limits": kinds.count("repeated_limit"),
        "early_close": ep.deal is not None and ep.k < s.K,
        "tool_calls": dict(ep.tool_calls),
        "tool_calls_total": L["n_calls"],
        "tool_errors": ep.tool_errors,
        "text_only_turns": L["text_only"],
        "model_turns": L["turns"],
        "api_retries": L["retries"],
        "usage": L["usage"],
        "usage_calls": L["usage_calls"],
        "usage_totals": L["usage_totals"],
        "latency_s": L["latency_s"],
        "scenario": {"public": s.public(), "hidden": hidden},
        "messages": L["messages"],
    }


def shelf_scenario_parts(s) -> dict:
    """{"public", "hidden"} of a shelf scenario for records: hidden adds the oracle plan."""
    pl = s.plan
    hidden = s.hidden()
    hidden["plan"] = {"assortment": list(pl.assortment), "messages": dict(pl.messages),
                      "units": dict(pl.units), "values": dict(pl.values), "slots_filled": pl.slots_filled}
    return {"public": s.public(), "hidden": hidden}


def shelf_episode_stats(ep) -> dict:
    """Shelf fields every record carries (HTTP runner and headless driver): everything
    ShelfEpisode.result() returns plus per-brand messages, stalls and repeated limits."""
    res = ep.result()
    kinds = [i["kind"] for i in ep.infos]
    out = dict(res)
    out.pop("seed", None)
    out.update({
        "engine_errors": out.pop("errors"),
        "brand_messages": {pid: t.k for pid, t in ep.talks.items() if t.k},
        "brands_contacted": sum(1 for t in ep.talks.values() if t.k),
        "messages_on_unlisted": sum(t.k for pid, t in ep.talks.items() if pid not in ep.deals),
        "stalls": kinds.count("stall"),
        "repeated_limits": kinds.count("repeated_limit"),
    })
    return out


def _shelf_record(ep, L: dict) -> dict:
    status = L["status"]
    if status == "abandoned":
        ep.finish()  # the model stopped: treated as finish, signed deals count
    stats = shelf_episode_stats(ep)
    if status == "error":
        sc, outcome = None, "error"
    else:
        sc = stats["score"]
        outcome = "abandoned" if status == "abandoned" else ep.end_reason
    rec = {
        "seed": L["seed"],
        "env": "shelf",
        "model": L["model"],
        "status": status,
        "score": sc,
        "outcome": outcome,
        "abandoned": status == "abandoned",
        "abandon_reason": L["reason"],
        "error": L["error"],
    }
    rec.update({k: v for k, v in stats.items() if k != "score"})
    rec.update({
        "tool_calls": dict(ep.tool_calls),
        "tool_calls_total": L["n_calls"],
        "tool_errors": ep.tool_errors,
        "text_only_turns": L["text_only"],
        "model_turns": L["turns"],
        "api_retries": L["retries"],
        "usage": L["usage"],
        "usage_calls": L["usage_calls"],
        "usage_totals": L["usage_totals"],
        "latency_s": L["latency_s"],
        "scenario": shelf_scenario_parts(ep.s),
        "messages": L["messages"],
    })
    return rec


def _season_record(ep, L: dict) -> dict:
    """Season episode record. A season the model stopped playing is completed by the fixed default (close
    open reviews with no further action, order nothing) and scored, flagged abandoned (see
    season.tools.complete_abandoned)."""
    from .season.tools import complete_abandoned, season_episode_stats, season_scenario_parts
    status = L["status"]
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
        sc = stats["score"]
        outcome = "abandoned" if status == "abandoned" else "done"
    rec = {
        "seed": L["seed"],
        "env": "season",
        "model": L["model"],
        "status": status,
        "score": sc,
        "outcome": outcome,
        "abandoned": status == "abandoned",
        "abandon_reason": L["reason"],
        "abandoned_at": stopped_at,
        "error": L["error"],
    }
    rec.update({k: v for k, v in stats.items() if k != "score"})
    rec.update({
        "tool_calls": dict(ep.tool_calls),
        "tool_calls_total": L["n_calls"],
        "tool_errors": ep.tool_errors,
        "text_only_turns": L["text_only"],
        "model_turns": L["turns"],
        "api_retries": L["retries"],
        "usage": L["usage"],
        "usage_calls": L["usage_calls"],
        "usage_totals": L["usage_totals"],
        "latency_s": L["latency_s"],
        "scenario": season_scenario_parts(ep.s),
        "messages": L["messages"],
    })
    return rec
