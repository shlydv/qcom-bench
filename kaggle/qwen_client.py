"""Qwen3 clients for one-deal, for the Kaggle run (not part of the `one_deal` package).

We render the chat template ourselves and call vLLM's raw /v1/completions endpoint, then
parse the Qwen3 output format (`<think>...</think>`, `<tool_call>{...}</tool_call>` blocks)
here, instead of relying on vLLM's server-side tool-call parsers.

- `parse_qwen_output(text)`: pure, standard library only.
- `QwenCompletionsClient`: a `one_deal.agent.ChatClient` over HTTP (urllib), thread-safe.
- `HFBatchClient`: fallback when vLLM does not install or start; transformers `generate`
  behind a batching queue, same output parsing.
- `hf_render`, `jinja_render`: prompt renderers (transformers tokenizer / jinja2 on the
  tokenizer_config.json template). Third-party imports are lazy.
- `start_vllm`, `wait_healthy`, `stop`: manage one `vllm serve` process per GPU.
"""

from __future__ import annotations

import json
import os
import queue
import random
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from typing import Callable, Optional

from one_deal.agent import ApiError, ContextFull

THINK_OPEN, THINK_CLOSE = "<think>", "</think>"
TC_OPEN, TC_CLOSE = "<tool_call>", "</tool_call>"
END_TOKENS = ("<|im_end|>", "<|endoftext|>")
MALFORMED_NAME = "malformed_tool_call"  # not a tool, so call_tool answers with an error
_NAME_RE = re.compile(r'"name"\s*:\s*"([^"\\]{1,80})"')


# ---------------------------------------------------------------- output parsing

def _strip_end_tokens(text: str) -> str:
    t = text
    while True:
        s = t.rstrip()
        for tok in END_TOKENS:
            if s.endswith(tok):
                t = s[: -len(tok)]
                break
        else:
            return t


def _decode_block(body: str):
    """JSON object of a tool_call block: strict first, then the first object with trailing junk
    ignored. Returns (obj, error_message)."""
    s = body.strip()
    try:
        return json.loads(s), None
    except json.JSONDecodeError as e:
        err = f"{e.msg} at char {e.pos}"
    i = s.find("{")
    if i >= 0:
        try:
            obj, _end = json.JSONDecoder().raw_decode(s[i:])
            return obj, None
        except json.JSONDecodeError:
            pass
    return None, err


def _tool_call_from_block(body: str, idx: int):
    """One OpenAI-format tool call from a block body; never raises. Returns (call, problem)."""
    cid = f"call_{idx}"
    obj, err = _decode_block(body)
    if isinstance(obj, dict) and isinstance(obj.get("function"), dict) and "name" not in obj:
        obj = obj["function"]  # {"function": {"name", "arguments"}} variant
    if isinstance(obj, dict) and isinstance(obj.get("name"), str) and obj["name"]:
        args = obj.get("arguments", obj.get("parameters", {}))
        problem = None
        if args is None:
            args_s = "{}"
        elif isinstance(args, str):
            # arguments given as a string: use it if it holds a JSON object, else pass the string
            # on as a JSON string so the runner answers "arguments must be a JSON object"
            try:
                inner = json.loads(args) if args.strip() else {}
            except json.JSONDecodeError:
                inner = None
            if isinstance(inner, dict):
                args_s = json.dumps(inner)
            else:
                args_s = json.dumps(args)
                problem = "arguments is a string that is not a JSON object"
        else:
            args_s = json.dumps(args)  # a non-object here gets a clear error from call_tool
        return ({"id": cid, "type": "function", "function": {"name": obj["name"], "arguments": args_s}},
                problem)
    if obj is None:
        # malformed JSON: keep the raw text as `arguments` (invalid JSON by construction), so
        # the runner returns "arguments are not valid JSON (...)" to the model as a tool error
        m = _NAME_RE.search(body)
        name = m.group(1) if m else MALFORMED_NAME
        raw = body.strip() or "<empty tool_call block>"
        return ({"id": cid, "type": "function", "function": {"name": name, "arguments": raw}},
                f"invalid JSON in tool_call block ({err})")
    # valid JSON of the wrong shape (no name): an unknown-tool error lists the real tools
    return ({"id": cid, "type": "function", "function": {"name": MALFORMED_NAME, "arguments": "{}"}},
            'tool_call block is not {"name": ..., "arguments": {...}}')


def parse_qwen_output(text: str) -> dict:
    """Split a raw Qwen3 completion into an assistant message for `one_deal.agent.run_episode`.

    Returns {"role": "assistant", "content": visible text (think and tool_call blocks removed,
    stripped; "" if none), "tool_calls": [...] or None, "reasoning_content": str or None,
    "raw_text": text, "truncated_thinking": bool} plus "parse_problems" (list of str) when a
    block was malformed and "unclosed_tool_call": True when the last block had no closing tag.
    """
    raw = text if isinstance(text, str) else ""
    t = _strip_end_tokens(raw)
    reasoning, truncated = None, False
    if THINK_CLOSE in t:
        head, rest = t.split(THINK_CLOSE, 1)
        pre, sep, think = head.partition(THINK_OPEN)
        reasoning = think if sep else head  # "</think>" alone: the template opened the block
        visible_pre = pre if sep else ""
        rest = visible_pre + rest
    elif THINK_OPEN in t:
        pre, _, think = t.partition(THINK_OPEN)
        reasoning, truncated, rest = think, True, pre  # thinking ran out of tokens: no calls
    else:
        rest = t
    if reasoning is not None:
        reasoning = reasoning.strip("\n")

    calls, problems, visible = [], [], []
    unclosed = False
    pos = 0
    if not truncated:
        while True:
            i = rest.find(TC_OPEN, pos)
            if i < 0:
                visible.append(rest[pos:])
                break
            visible.append(rest[pos:i])
            j = rest.find(TC_CLOSE, i + len(TC_OPEN))
            if j < 0:
                body, pos, unclosed = rest[i + len(TC_OPEN):], len(rest), True
            else:
                body, pos = rest[i + len(TC_OPEN):j], j + len(TC_CLOSE)
            call, problem = _tool_call_from_block(body, len(calls) + 1)
            calls.append(call)
            if problem:
                problems.append(f"call_{len(calls)}: {problem}")
            if unclosed:
                break
    else:
        visible.append(rest)
    content = "".join(visible).replace(TC_CLOSE, "").strip()
    out = {"role": "assistant", "content": content, "tool_calls": calls or None,
           "reasoning_content": reasoning, "raw_text": raw, "truncated_thinking": truncated}
    if problems:
        out["parse_problems"] = problems
    if unclosed:
        out["unclosed_tool_call"] = True
    return out


# ---------------------------------------------------------------- conversation for the template

def to_template_messages(messages: list, keep_reasoning_turns: int = 1) -> list:
    """The runner's history -> messages for the Qwen3 chat template. Keeps system, user and
    tool messages; for assistant messages passes content, tool_calls (arguments left as stored:
    a JSON string) and reasoning_content, the latter only for the last `keep_reasoning_turns`
    assistant messages (0 = never), so old thinking does not pile up in the prompt. (The
    template itself keeps reasoning for every assistant turn after the last user message.)
    Log-only keys are dropped; the input history is not modified."""
    keep = max(0, int(keep_reasoning_turns))
    n_assistant = sum(1 for m in messages if m.get("role") == "assistant")
    first_kept = n_assistant - keep  # assistant index from which reasoning is passed
    seen = 0
    out = []
    for m in messages:
        role = m.get("role")
        content = m.get("content") if isinstance(m.get("content"), str) else ""
        if role in ("system", "user"):
            out.append({"role": role, "content": content})
        elif role == "tool":
            out.append({"role": "tool", "content": content, "tool_call_id": m.get("tool_call_id")})
        elif role == "assistant":
            d = {"role": "assistant", "content": content}
            rc = m.get("reasoning_content")
            if isinstance(rc, str) and rc and seen >= first_kept:
                d["reasoning_content"] = rc
            seen += 1
            tcs = []
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") if isinstance(tc, dict) else None
                if not isinstance(fn, dict):
                    continue
                args = fn.get("arguments")
                if not isinstance(args, (str, dict)):
                    args = json.dumps(args)
                tcs.append({"id": tc.get("id"), "type": "function",
                            "function": {"name": str(fn.get("name")), "arguments": args}})
            if tcs:
                d["tool_calls"] = tcs
            out.append(d)
    return out


# ---------------------------------------------------------------- renderers

def hf_render(model_name: str):
    """render(conversation, tools, enable_thinking) -> prompt, using the model's own tokenizer
    chat template (transformers, imported lazily). The returned function also has
    `.count_tokens(text)` and `.tokenizer`. Guarded by a lock (tokenizers are not reliably
    thread-safe)."""
    from transformers import AutoTokenizer  # lazy

    tok = AutoTokenizer.from_pretrained(model_name)
    lock = threading.Lock()

    def render(conversation, tools, enable_thinking=True):
        with lock:
            return tok.apply_chat_template(conversation, tools=tools, tokenize=False,
                                           add_generation_prompt=True, enable_thinking=enable_thinking)

    def count_tokens(text):
        with lock:
            return len(tok(text, add_special_tokens=False)["input_ids"])

    render.count_tokens = count_tokens
    render.tokenizer = tok
    return render


def jinja_render(tokenizer_config_path):
    """The same as hf_render with jinja2 directly on tokenizer_config.json's chat_template
    (sandboxed, trim_blocks + lstrip_blocks, `tojson` filter, `raise_exception`), as
    transformers does it. For local tests; no tokenizer, so no token counting."""
    import jinja2  # lazy
    from jinja2.sandbox import ImmutableSandboxedEnvironment

    with open(tokenizer_config_path) as f:
        cfg = json.load(f)

    def raise_exception(message):
        raise jinja2.exceptions.TemplateError(message)

    def tojson(x, ensure_ascii=False, indent=None, separators=None, sort_keys=False):
        return json.dumps(x, ensure_ascii=ensure_ascii, indent=indent, separators=separators,
                          sort_keys=sort_keys)

    env = ImmutableSandboxedEnvironment(trim_blocks=True, lstrip_blocks=True,
                                        extensions=["jinja2.ext.loopcontrols"])
    env.filters["tojson"] = tojson
    env.globals["raise_exception"] = raise_exception
    template = env.from_string(cfg["chat_template"])
    specials = {k: cfg.get(k) for k in ("bos_token", "eos_token", "pad_token")}
    lock = threading.Lock()

    def render(conversation, tools, enable_thinking=True):
        with lock:
            return template.render(messages=conversation, tools=tools, add_generation_prompt=True,
                                   enable_thinking=enable_thinking, **specials)

    return render


# ---------------------------------------------------------------- vLLM completions client

class QwenCompletionsClient:
    """POST {base_url}/completions with a prompt we render ourselves. Thread-safe: no shared
    mutable state apart from a locked RNG for backoff jitter (the renderer has its own lock).

    If `render` has a `count_tokens` attribute and `context_len` is set, max_tokens is cut to
    what still fits in the context; a prompt that leaves fewer than `min_new_tokens` raises a
    ContextFull: the runner records the episode as abandoned (reason context_full, score 0)."""

    def __init__(self, base_url: str, model: str, render: Callable, *, max_tokens: int = 2048,
                 temperature: float = 0.6, top_p: float = 0.95, top_k: int = 20,
                 enable_thinking: bool = True, keep_reasoning_turns: int = 1,
                 timeout: float = 300, retries: int = 4,
                 backoff_base: float = 2.0, backoff_max: float = 60.0,
                 context_len: Optional[int] = None, min_new_tokens: int = 256,
                 sleep: Callable[[float], None] = time.sleep):
        self.url = base_url.rstrip("/") + "/completions"
        self.model = model
        self.render = render
        self.max_tokens = max_tokens
        self.temperature, self.top_p, self.top_k = temperature, top_p, top_k
        self.enable_thinking = enable_thinking
        self.keep_reasoning_turns = keep_reasoning_turns
        self.timeout = timeout
        self.retries = retries
        self.backoff_base, self.backoff_max = backoff_base, backoff_max
        self.context_len = context_len
        self.min_new_tokens = min_new_tokens
        self._sleep = sleep
        self._rng = random.Random()
        self._rng_lock = threading.Lock()

    def __repr__(self):
        return f"QwenCompletionsClient(url={self.url!r}, model={self.model!r})"

    def settings(self) -> dict:
        return {"max_tokens": self.max_tokens, "temperature": self.temperature, "top_p": self.top_p,
                "top_k": self.top_k, "enable_thinking": self.enable_thinking,
                "keep_reasoning_turns": self.keep_reasoning_turns, "timeout": self.timeout,
                "retries": self.retries, "context_len": self.context_len}

    def _backoff(self, attempt: int, retry_after: Optional[float]) -> float:
        d = min(self.backoff_max, self.backoff_base * (2 ** attempt))
        with self._rng_lock:
            d = self._rng.uniform(0.5 * d, d)
        if retry_after is not None:
            d = max(d, min(retry_after, self.backoff_max))
        return d

    def build_prompt(self, messages: list, tools: list) -> str:
        return self.render(to_template_messages(messages, self.keep_reasoning_turns), tools,
                           self.enable_thinking)

    def complete(self, messages: list, tools: list) -> dict:
        prompt = self.build_prompt(messages, tools)
        max_tokens = self.max_tokens
        count = getattr(self.render, "count_tokens", None)
        n_prompt = None
        if count is not None and self.context_len:
            n_prompt = count(prompt)
            room = self.context_len - n_prompt
            if room < self.min_new_tokens:
                # the agent's doing: run_episode records it as abandoned (context_full), score 0
                raise ContextFull(f"context full: prompt {n_prompt} tokens, context {self.context_len}, "
                                  f"fewer than {self.min_new_tokens} left for the answer")
            max_tokens = min(max_tokens, room)
        body = {"model": self.model, "prompt": prompt, "max_tokens": max_tokens,
                "temperature": self.temperature, "top_p": self.top_p, "top_k": self.top_k,
                "stop": ["<|im_end|>"], "skip_special_tokens": False}
        data = json.dumps(body).encode()
        last = None
        for attempt in range(self.retries + 1):
            retry_after = None
            try:
                req = urllib.request.Request(self.url, data=data, method="POST",
                                             headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    raw = resp.read()
                return self._parse(raw, attempt, max_tokens)
            except urllib.error.HTTPError as e:
                try:
                    snippet = e.read()[:300].decode("utf-8", "replace")
                except Exception:  # pragma: no cover
                    snippet = ""
                retryable = e.code == 429 or 500 <= e.code <= 599
                last = ApiError(f"HTTP {e.code} from {self.url}: {snippet}", e.code, retryable, attempt + 1)
                ra = e.headers.get("Retry-After") if e.headers else None
                try:
                    retry_after = float(ra) if ra is not None else None
                except ValueError:
                    retry_after = None
            except (socket.timeout, TimeoutError) as e:
                last = ApiError(f"timeout after {self.timeout}s ({e})", None, True, attempt + 1)
            except urllib.error.URLError as e:
                is_to = isinstance(e.reason, (socket.timeout, TimeoutError))
                last = ApiError(f"{'timeout' if is_to else 'connection error'}: {e.reason}", None, True,
                                attempt + 1)
            except (ConnectionError, OSError) as e:
                last = ApiError(f"connection error: {type(e).__name__}: {e}", None, True, attempt + 1)
            if not last.retryable or attempt >= self.retries:
                last.attempts = attempt + 1
                raise last
            self._sleep(self._backoff(attempt, retry_after))
        raise last  # pragma: no cover

    def _parse(self, raw: bytes, attempt: int, max_tokens: int) -> dict:
        try:
            d = json.loads(raw)
            choice = d["choices"][0]
            text = choice["text"]
            if not isinstance(text, str):
                raise TypeError("text is not a string")
        except Exception as e:
            raise ApiError(f"malformed response ({type(e).__name__}): {raw[:200]!r}", 200, False, attempt + 1)
        out = parse_qwen_output(text)
        out["finish_reason"] = choice.get("finish_reason")
        out["max_tokens"] = max_tokens
        if isinstance(d.get("usage"), dict):
            out["usage"] = d["usage"]
        out["retries"] = attempt
        return out


# ---------------------------------------------------------------- transformers fallback

class _Job:
    __slots__ = ("prompt", "event", "result", "error")

    def __init__(self, prompt):
        self.prompt = prompt
        self.event = threading.Event()
        self.result = None
        self.error = None


_STOP = object()


class HFBatchClient:
    """Fallback client: transformers `generate` in fp16 on one GPU, batched across callers.

    `complete` renders the prompt and puts it on a queue; one worker thread takes up to
    `max_batch` waiting prompts (whatever arrived within `max_wait_ms` of the first), left-pads,
    runs one sampled `generate`, decodes only the new tokens with special tokens kept, and hands
    each caller its text, which goes through `parse_qwen_output`. Usage reports prompt and
    completion token counts. An exception in the worker is raised in every waiting caller.
    `close()` stops the worker and fails anything still queued.

    For tests, pass `render` and `batch_generate(prompts) -> [(text, n_prompt, n_completion)]`
    to skip loading torch/transformers."""

    def __init__(self, model_name: str, gpu_index: int, *, max_tokens: int = 2048,
                 temperature: float = 0.6, top_p: float = 0.95, top_k: int = 20,
                 enable_thinking: bool = True, keep_reasoning_turns: int = 1,
                 max_batch: int = 16, max_wait_ms: float = 50,
                 render: Optional[Callable] = None, batch_generate: Optional[Callable] = None):
        self.model = model_name
        self.gpu_index = gpu_index
        self.max_tokens = max_tokens
        self.temperature, self.top_p, self.top_k = temperature, top_p, top_k
        self.enable_thinking = enable_thinking
        self.keep_reasoning_turns = keep_reasoning_turns
        self.max_batch = max(1, int(max_batch))
        self.max_wait = max_wait_ms / 1000.0
        self._tok = self._model = None
        if batch_generate is None:
            self._load()
            batch_generate = self._generate
        if render is None:
            render = self._hf_render()
        self.render = render
        self._batch_generate = batch_generate
        self._q: "queue.Queue" = queue.Queue()
        self._closed = False
        self._close_lock = threading.Lock()
        self.batches = []  # batch sizes, for the log
        self._thread = threading.Thread(target=self._loop, name=f"hf-batch-{model_name}", daemon=True)
        self._thread.start()

    def __repr__(self):
        return f"HFBatchClient(model={self.model!r}, gpu={self.gpu_index})"

    def settings(self) -> dict:
        return {"max_tokens": self.max_tokens, "temperature": self.temperature, "top_p": self.top_p,
                "top_k": self.top_k, "enable_thinking": self.enable_thinking,
                "keep_reasoning_turns": self.keep_reasoning_turns, "max_batch": self.max_batch,
                "max_wait_ms": self.max_wait * 1000}

    # -- real model (unverified locally: needs torch + a GPU)
    def _load(self):
        import torch  # lazy
        from transformers import AutoModelForCausalLM, AutoTokenizer

        self._torch = torch
        self._device = f"cuda:{self.gpu_index}"
        tok = AutoTokenizer.from_pretrained(self.model)
        tok.padding_side = "left"
        if tok.pad_token is None:
            tok.pad_token = "<|endoftext|>"
        self._tok = tok
        self._model = AutoModelForCausalLM.from_pretrained(self.model, torch_dtype=torch.float16).to(self._device)
        self._model.eval()
        self._eos_ids = [i for i in (tok.convert_tokens_to_ids(t) for t in END_TOKENS)
                         if isinstance(i, int) and i >= 0]
        self._tok_lock = threading.Lock()

    def _hf_render(self):
        tok, lock = self._tok, threading.Lock()
        if tok is None:
            raise ValueError("render is required when batch_generate is given")

        def render(conversation, tools, enable_thinking=True):
            with lock:
                return tok.apply_chat_template(conversation, tools=tools, tokenize=False,
                                               add_generation_prompt=True, enable_thinking=enable_thinking)
        return render

    def _generate(self, prompts):
        torch, tok = self._torch, self._tok
        enc = tok(prompts, return_tensors="pt", padding=True, add_special_tokens=False).to(self._device)
        with torch.inference_mode():
            out = self._model.generate(**enc, max_new_tokens=self.max_tokens, do_sample=True,
                                       temperature=self.temperature, top_p=self.top_p, top_k=self.top_k,
                                       pad_token_id=tok.pad_token_id, eos_token_id=self._eos_ids)
        width = enc["input_ids"].shape[1]
        res = []
        for i in range(len(prompts)):
            ids = out[i, width:].tolist()
            n = len(ids)
            for k, t in enumerate(ids):
                if t in self._eos_ids:
                    n = k + 1
                    break
            text = tok.decode(ids[:n], skip_special_tokens=False)
            res.append((text, int(enc["attention_mask"][i].sum().item()), n))
        del enc, out
        return res

    # -- queue
    def _loop(self):
        stop = False
        while not stop:
            item = self._q.get()
            if item is _STOP:
                break
            batch = [item]
            deadline = time.monotonic() + self.max_wait
            while len(batch) < self.max_batch:
                left = deadline - time.monotonic()
                try:
                    nxt = self._q.get(timeout=max(0.0, left)) if left > 0 else self._q.get_nowait()
                except queue.Empty:
                    break
                if nxt is _STOP:
                    stop = True
                    break
                batch.append(nxt)
            try:
                results = self._batch_generate([j.prompt for j in batch])
                if len(results) != len(batch):
                    raise RuntimeError(f"batch_generate returned {len(results)} results for {len(batch)} prompts")
                self.batches.append(len(batch))
                for j, r in zip(batch, results):
                    j.result = r
            except BaseException as e:  # every waiting caller gets it; the worker keeps serving
                for j in batch:
                    j.error = e
            for j in batch:
                j.event.set()
        self._fail_pending(RuntimeError("HFBatchClient closed"))

    def _fail_pending(self, err):
        while True:
            try:
                j = self._q.get_nowait()
            except queue.Empty:
                return
            if j is not _STOP:
                j.error = err
                j.event.set()

    def complete(self, messages: list, tools: list) -> dict:
        if self._closed:
            raise RuntimeError("HFBatchClient is closed")
        prompt = self.render(to_template_messages(messages, self.keep_reasoning_turns), tools,
                           self.enable_thinking)
        job = _Job(prompt)
        self._q.put(job)
        while not job.event.wait(1.0):
            if not self._thread.is_alive():  # worker died outside its try block
                self._fail_pending(RuntimeError("HFBatchClient worker is not running"))
                if not job.event.is_set():
                    raise RuntimeError("HFBatchClient worker is not running")
        if job.error is not None:
            raise RuntimeError(f"transformers generate failed: {type(job.error).__name__}: {job.error}") \
                from job.error
        text, n_prompt, n_completion = job.result
        out = parse_qwen_output(text)
        out["usage"] = {"prompt_tokens": int(n_prompt), "completion_tokens": int(n_completion),
                        "total_tokens": int(n_prompt) + int(n_completion)}
        return out

    def close(self, timeout: float = 600):
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
        self._q.put(_STOP)
        self._thread.join(timeout)
        self._fail_pending(RuntimeError("HFBatchClient closed"))
        self._model = None
        torch = getattr(self, "_torch", None)
        if torch is not None:
            try:
                torch.cuda.empty_cache()
            except Exception:
                pass


# ---------------------------------------------------------------- vLLM server processes

def start_vllm(model: str, gpu_index: int, port: int, log_path, max_model_len: int = 16384,
               extra_args=()) -> subprocess.Popen:
    """Launch `vllm serve` on one GPU (CUDA_VISIBLE_DEVICES), fp16, logging to `log_path`."""
    exe = shutil.which("vllm")
    cmd = ([exe, "serve", model] if exe else
           [sys.executable, "-m", "vllm.entrypoints.openai.api_server", "--model", model])
    cmd += ["--host", "127.0.0.1", "--port", str(port), "--dtype", "half",
            "--gpu-memory-utilization", "0.90", "--max-num-seqs", "32",
            "--max-model-len", str(max_model_len), *extra_args]
    env = dict(os.environ)
    env["CUDA_VISIBLE_DEVICES"] = str(gpu_index)
    os.makedirs(os.path.dirname(os.path.abspath(log_path)), exist_ok=True)
    logf = open(log_path, "ab", buffering=0)
    logf.write(("$ CUDA_VISIBLE_DEVICES=%s %s\n" % (gpu_index, " ".join(cmd))).encode())
    proc = subprocess.Popen(cmd, stdout=logf, stderr=subprocess.STDOUT, env=env, start_new_session=True)
    proc._one_deal_log = logf  # closed by stop()
    proc._one_deal_log_path = str(log_path)
    return proc


def wait_healthy(port: int, timeout_s: float, proc: Optional[subprocess.Popen] = None,
                 interval_s: float = 5.0) -> bool:
    """Poll http://127.0.0.1:<port>/health until 200 (True), the process exits or the timeout
    passes (False)."""
    deadline = time.monotonic() + timeout_s
    url = f"http://127.0.0.1:{port}/health"
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            return False
        try:
            with urllib.request.urlopen(url, timeout=5) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(interval_s)
    return False


def stop(proc: Optional[subprocess.Popen], grace_s: float = 30.0):
    """SIGTERM the server's process group, wait, then SIGKILL. Safe to call twice or on None."""
    if proc is None:
        return
    try:
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                proc.terminate()
            try:
                proc.wait(grace_s)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    proc.kill()
                proc.wait(10)
    finally:
        f = getattr(proc, "_one_deal_log", None)
        if f is not None and not f.closed:
            f.close()


def tail(path, n: int = 80) -> str:
    try:
        with open(path, "rb") as f:
            lines = f.read().decode("utf-8", "replace").splitlines()
        return "\n".join(lines[-n:])
    except OSError as e:
        return f"(no log: {e})"
