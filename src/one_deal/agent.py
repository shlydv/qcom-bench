"""Agent runner: a chat client protocol, an HTTP client for OpenAI-compatible
/chat/completions endpoints (stdlib urllib), a scripted client for tests and demos, and
`run_episode`, which plays one seed through the tool layer.

The API key is read from the environment only (ONE_DEAL_API_KEY). It is never printed and
never written: error strings that could carry it are scrubbed.
"""

from __future__ import annotations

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
    """POST {base_url}/chat/completions. Retries timeouts, connection errors, 429 and 5xx up to
    `max_retries` times with exponential backoff and full jitter; any other 4xx fails at once.

    passthrough_keys: keys of stored assistant messages sent back to the API on later requests
    besides the wire keys, when present with a string value (default: reasoning_content). The
    stored history is not changed; this only shapes the request body."""

    def __init__(self, base_url: str, model: str, api_key: Optional[str] = None, *,
                 timeout: float = 120.0, max_retries: int = 4, backoff_base: float = 2.0,
                 backoff_max: float = 60.0, temperature: Optional[float] = None,
                 max_tokens: Optional[int] = 2048, extra_body: Optional[dict] = None,
                 sleep: Callable[[float], None] = time.sleep, rng: Optional[random.Random] = None,
                 passthrough_keys: Iterable[str] = DEFAULT_PASSTHROUGH):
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
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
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
            except urllib.error.URLError as e:
                is_to = isinstance(e.reason, (socket.timeout, TimeoutError))
                last = ApiError(self.scrub(f"{'timeout' if is_to else 'connection error'}: {e.reason}"),
                                None, True, attempt + 1)
            except (ConnectionError, OSError) as e:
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


class ScriptedChatClient:
    """Plays a scripted baseline through tool calls, one episode per instance.

    The policy is first run on a private copy of the episode to get its action sequence (the
    brand is deterministic). Each turn the client checks the previous tool result against what
    the policy saw (standing offer, message count); any divergence raises, which the runner
    records as an error. Turn 1 also calls get_forecast (free), so two calls share a message."""

    def __init__(self, policy: Union[str, Callable], seed: int, call_forecast: bool = True):
        from .baselines import BASELINES
        fn = BASELINES[policy] if isinstance(policy, str) else policy
        shadow = fn(_RecordingEpisode(seed))
        self.plan = shadow.actions
        self.turn = 0
        self.i = 0
        self.call_forecast = call_forecast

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


def run_episode(client: ChatClient, seed: int, *, model: Optional[str] = None,
                max_tool_calls: int = 40, max_text_only: int = 2) -> dict:
    """Play one seed. Returns a JSON-serialisable record (see README, "Episode records")."""
    ep = Episode(seed)
    s = ep.s
    messages = [{"role": "system", "content": ep.agent_brief()},
                {"role": "user", "content": kickoff(ep)}]
    status, reason, error = "running", None, None
    n_calls = text_only = streak = turns = retries = 0
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    usage_seen = False
    usage_calls = []  # one entry per answered model call: its usage exactly as returned (or None)
    usage_totals = new_usage_totals()
    latencies = []
    t_start = time.monotonic()
    while True:
        t0 = time.monotonic()
        try:
            out = client.complete(list(messages), TOOL_SPECS)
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
            messages.append({"role": "user", "content": NUDGE})
            continue
        streak = 0
        for cid, name, raw in calls:
            n_calls += 1
            args, perr = _parse_args(raw)
            result = record_tool_error(ep, name, f"{name}: {perr}") if perr else call_tool(ep, name, args)
            messages.append({"role": "tool", "tool_call_id": cid, "content": json.dumps(result)})
            if not ep.done and n_calls >= max_tool_calls:
                status, reason = "abandoned", "tool_call_cap"
                break
        if status == "abandoned":
            break
        if ep.done:
            status = "done"
            break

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
        "seed": seed,
        "model": model,
        "status": status,
        "score": sc,
        "outcome": outcome,
        "abandoned": status == "abandoned",
        "abandon_reason": reason,
        "error": error,
        "final_terms": ep.deal.as_dict() if ep.deal is not None else None,
        "gain": ep.gain(),
        "messages_used": ep.k,
        "productive_exchanges": ep.brand.n,
        "stalls": kinds.count("stall"),
        "repeated_limits": kinds.count("repeated_limit"),
        "early_close": ep.deal is not None and ep.k < s.K,
        "tool_calls": dict(ep.tool_calls),
        "tool_calls_total": n_calls,
        "tool_errors": ep.tool_errors,
        "text_only_turns": text_only,
        "model_turns": turns,
        "api_retries": retries,
        "usage": usage if usage_seen else None,
        "usage_calls": usage_calls,
        "usage_totals": usage_totals,
        "latency_s": {"total": round(time.monotonic() - t_start, 4),
                      "model_calls": latencies},
        "scenario": {"public": s.public(), "hidden": hidden},
        "messages": messages,
    }
