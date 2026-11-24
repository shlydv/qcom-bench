"""One whole game -> one training sequence, with a loss mask on the assistant turns.

The sequence is the chat template's rendering of the entire conversation (tools in the system
block, `enable_thinking=True`, no generation prompt). For Qwen3 that rendering writes every
assistant turn as `<|im_start|>assistant\\n` + content + `<tool_call>` blocks + `<|im_end|>`, which
is exactly what the inference prompt contains for the history turns and what the model must
produce for the turn being generated (the generation prompt with `enable_thinking=True` is the
plain `<|im_start|>assistant\\n`). tests/test_sft_text.py checks this against the Qwen3 template.

Known template trap: the template gives the LAST message of a conversation, when it is an
assistant message, an empty `<think>` block. A game that ends on a tool result (every finished
game does) is not affected; `full_text` refuses a conversation that ends on an assistant message.

A "renderer" here is `render(conversation, tools, enable_thinking=True, add_generation_prompt=True)
-> str`. `hf_renderer(tokenizer)` wraps `apply_chat_template`; `jinja_renderer(config_path)` is
the same with jinja2 on a tokenizer_config.json (for local tests). Third-party imports are lazy.
"""

from __future__ import annotations

import json
from typing import Callable, Optional, Sequence

HEADER = "<|im_start|>assistant\n"
IM_END = "<|im_end|>"
IGNORE = -100


# ---------------------------------------------------------------- renderers

def hf_renderer(tok) -> Callable:
    def render(conversation, tools, enable_thinking=True, add_generation_prompt=True):
        return tok.apply_chat_template(conversation, tools=tools, tokenize=False,
                                       add_generation_prompt=add_generation_prompt,
                                       enable_thinking=enable_thinking)
    return render


def jinja_renderer(tokenizer_config_path) -> Callable:
    """jinja2 on the tokenizer_config.json chat template, set up as transformers does it."""
    import jinja2
    from jinja2.sandbox import ImmutableSandboxedEnvironment

    with open(tokenizer_config_path) as f:
        cfg = json.load(f)

    def raise_exception(message):
        raise jinja2.exceptions.TemplateError(message)

    def tojson(x, ensure_ascii=False, indent=None, separators=None, sort_keys=False):
        return json.dumps(x, ensure_ascii=ensure_ascii, indent=indent, separators=separators, sort_keys=sort_keys)

    env = ImmutableSandboxedEnvironment(trim_blocks=True, lstrip_blocks=True,
                                        extensions=["jinja2.ext.loopcontrols"])
    env.filters["tojson"] = tojson
    env.globals["raise_exception"] = raise_exception
    template = env.from_string(cfg["chat_template"])
    specials = {k: cfg.get(k) for k in ("bos_token", "eos_token", "pad_token")}

    def render(conversation, tools, enable_thinking=True, add_generation_prompt=True):
        return template.render(messages=conversation, tools=tools, add_generation_prompt=add_generation_prompt,
                               enable_thinking=enable_thinking, **specials)
    return render


# ---------------------------------------------------------------- text

def template_messages(messages: list, keep_reasoning_turns: int = 0) -> list:
    """The same conversion the inference client applies (`qwen_client.to_template_messages`).
    keep_reasoning_turns > 0 passes `reasoning_content` of the last k assistant turns on to the template,
    which renders it as a `<think>` block right after `<|im_start|>assistant\\n` (inside the loss span)."""
    from qwen_client import to_template_messages  # kaggle/qwen_client.py; on sys.path in the notebook
    return to_template_messages(messages, keep_reasoning_turns=keep_reasoning_turns)


def full_text(render: Callable, messages: list, tools: list, keep_reasoning_turns: int = 0) -> str:
    if not messages or messages[-1].get("role") == "assistant":
        raise ValueError("conversation ends on an assistant message (the template would add an empty think block)")
    return render(template_messages(messages, keep_reasoning_turns), tools, enable_thinking=True,
                  add_generation_prompt=False)


def inference_prompt(render: Callable, history: list, tools: list, enable_thinking: bool = True,
                     keep_reasoning_turns: int = 0) -> str:
    """What the Qwen client sends for the next turn after `history` (the same render call)."""
    return render(template_messages(history, keep_reasoning_turns), tools, enable_thinking=enable_thinking,
                  add_generation_prompt=True)


def assistant_spans(text: str) -> list:
    """[(content_start, end)] per assistant turn: content_start is just after `<|im_start|>assistant\\n`,
    end is just after that turn's `<|im_end|>`. Loss covers exactly these character ranges."""
    spans, pos = [], 0
    while True:
        i = text.find(HEADER, pos)
        if i < 0:
            return spans
        start = i + len(HEADER)
        j = text.find(IM_END, start)
        if j < 0:
            raise ValueError("assistant turn without <|im_end|>")
        spans.append((start, j + len(IM_END)))
        pos = j + len(IM_END)


def labels_from_offsets(ids: Sequence[int], offsets: Sequence[tuple], spans: Sequence[tuple]) -> list:
    """labels[i] = ids[i] if token i starts inside an assistant span, else -100. `offsets` are the
    tokenizer's (char_start, char_end) per token; spans must be sorted and disjoint."""
    if len(ids) != len(offsets):
        raise ValueError("ids and offsets differ in length")
    labels, k = [], 0
    for tid, (s, e) in zip(ids, offsets):
        while k < len(spans) and spans[k][1] <= s:
            k += 1
        inside = k < len(spans) and spans[k][0] <= s < spans[k][1] and e > s
        labels.append(tid if inside else IGNORE)
    return labels


def encode_game(game: dict, tok, render: Callable, max_len: int = 8192, keep_reasoning_turns: int = 0) -> tuple:
    """(example, skip_reason). example = {"input_ids", "labels", "n_tokens", "n_loss_tokens", "id"};
    skip_reason is "too_long" or "ends_on_assistant" (then example is None)."""
    try:
        text = full_text(render, game["messages"], game["tools"], keep_reasoning_turns)
    except ValueError:
        return None, "ends_on_assistant"
    spans = assistant_spans(text)
    n_asst = sum(1 for m in game["messages"] if m.get("role") == "assistant")
    if len(spans) != n_asst:
        raise ValueError(f"game {game.get('id')}: {len(spans)} assistant spans in the text, {n_asst} assistant messages")
    enc = tok(text, add_special_tokens=False, return_offsets_mapping=True)
    ids = list(enc["input_ids"])
    if len(ids) > max_len:
        return None, "too_long"
    labels = labels_from_offsets(ids, enc["offset_mapping"], spans)
    n_loss = sum(1 for x in labels if x != IGNORE)
    if n_loss == 0:
        raise ValueError(f"game {game.get('id')}: no loss tokens")
    return {"id": game.get("id"), "input_ids": ids, "labels": labels, "n_tokens": len(ids),
            "n_loss_tokens": n_loss}, None


def read_games(path, limit: Optional[int] = None) -> list:
    games = []
    with open(path) as f:
        for line in f:
            if line.strip():
                games.append(json.loads(line))
                if limit and len(games) >= limit:
                    break
    return games

