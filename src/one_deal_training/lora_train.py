"""LoRA fine-tuning of Qwen3-1.7B on whole games, one process per GPU.

    python -m one_deal_training.lora_train --model Qwen/Qwen3-1.7B --data filtered.jsonl --out DIR

Plain PyTorch loop (no Trainer): batch size 1 game, gradient accumulation, fp16 autocast with a
GradScaler, fp32 LoRA weights, gradient checkpointing. The loss is computed only at assistant
tokens: the hidden states of those positions go through `lm_head` in chunks, so the full
(seq_len x vocab) logits are never built (an 8k-token game would need ~5 GB for them in fp32).
The loss of a game is the mean over its assistant tokens; an optimizer step averages the games
of its accumulation group.

Everything that does not need torch (schedule, step planning, batching order, the log format)
is a plain function and unit-tested; the model code is unverified without a GPU.
Output in --out: epoch-N/ and final/ (adapters), train_log.txt, train_meta.json.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import sys
import time
from pathlib import Path

LORA_TARGETS = ["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]


# ---------------------------------------------------------------- pure helpers

def steps_per_epoch(n_games: int, accum: int) -> int:
    return math.ceil(n_games / accum)


def total_steps(n_games: int, epochs: int, accum: int, max_steps: int = 0) -> int:
    t = steps_per_epoch(n_games, accum) * epochs
    return min(t, max_steps) if max_steps and max_steps > 0 else t


def lr_at(step: int, total: int, base_lr: float, warmup_frac: float = 0.03) -> float:
    """Learning rate for optimizer step `step` (0-based): linear warmup over the first
    ceil(warmup_frac * total) steps, then cosine decay to 0 at step `total`."""
    warm = max(1, math.ceil(warmup_frac * total))
    if step < warm:
        return base_lr * (step + 1) / warm
    prog = (step - warm) / max(1, total - warm)
    return base_lr * 0.5 * (1.0 + math.cos(math.pi * min(1.0, prog)))


def epoch_order(n: int, epoch: int, seed: int) -> list:
    """Game order of one epoch: a shuffle fixed by (seed, epoch)."""
    idx = list(range(n))
    random.Random(f"{seed}:{epoch}").shuffle(idx)
    return idx


def groups(order: list, accum: int) -> list:
    """Accumulation groups of one epoch (the last may be shorter)."""
    return [order[i:i + accum] for i in range(0, len(order), accum)]


def log_line(step: int, total: int, epoch: int, loss: float, lr: float, tokens: int, elapsed: float,
             skipped: int) -> str:
    return (f"step {step}/{total} epoch {epoch} loss {loss:.4f} lr {lr:.3e} loss_tokens_seen {tokens} "
            f"skipped_steps {skipped} elapsed_s {elapsed:.0f}")


def parse_log(path) -> list:
    """[(step, loss)] from a train_log.txt written by log_line."""
    out = []
    try:
        for line in Path(path).read_text().splitlines():
            parts = line.split()
            if len(parts) > 5 and parts[0] == "step" and parts[4] == "loss":
                out.append((int(parts[1].split("/")[0]), float(parts[5])))
    except OSError:
        pass
    return out


# ---------------------------------------------------------------- training (needs torch, GPU)

def disable_torchao_dispatch():
    """Kaggle's image ships torchao 0.10; peft's LoRA dispatcher raises ImportError on any torchao
    older than 0.16 the moment it builds a LoRA layer. We never use torchao, so tell peft it is
    absent (first Kaggle run, Nov 23 2026, failed exactly here)."""
    for name in ("peft.tuners.lora.torchao", "peft.import_utils"):
        try:
            mod = __import__(name, fromlist=["x"])
            mod.is_torchao_available = lambda: False
        except Exception:  # a peft without these modules has no such check
            pass


KEEP_ALL_REASONING = 10 ** 6


def build_examples(path, model_name: str, max_len: int, limit=None, keep_reasoning_turns: int = 0):
    from transformers import AutoTokenizer

    from .sft_text import encode_game, hf_renderer, read_games

    tok = AutoTokenizer.from_pretrained(model_name)
    render = hf_renderer(tok)
    games = read_games(path, limit)
    examples, skipped = [], {"too_long": 0, "ends_on_assistant": 0}
    for g in games:
        ex, why = encode_game(g, tok, render, max_len, keep_reasoning_turns)
        if ex is None:
            skipped[why] += 1
        else:
            examples.append(ex)
    return examples, skipped, len(games)


def chunked_loss(lm_head, hidden, targets, chunk: int = 1024):
    """Sum of token cross-entropies of `hidden` (N, H) against `targets` (N,), `lm_head` applied
    chunk by chunk under checkpointing, so only one chunk's fp32 logits live at a time."""
    import torch
    import torch.nn.functional as F
    from torch.utils.checkpoint import checkpoint

    def part(h, y):
        return F.cross_entropy(lm_head(h).float(), y, reduction="sum")

    total = hidden.new_zeros((), dtype=torch.float32)
    for i in range(0, hidden.shape[0], chunk):
        total = total + checkpoint(part, hidden[i:i + chunk], targets[i:i + chunk], use_reentrant=False)
    return total


def run(args) -> dict:
    import torch
    from peft import LoraConfig, get_peft_model
    from transformers import AutoModelForCausalLM

    t_start = time.time()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    log_path = out / "train_log.txt"
    log_f = open(log_path, "a", buffering=1)

    def log(msg, to_file=False):
        print(msg, flush=True)
        if to_file:
            log_f.write(msg + "\n")

    torch.manual_seed(args.seed)
    random.seed(args.seed)
    examples, skipped, n_read = build_examples(args.data, args.model, args.max_len, args.limit_games,
                                                 KEEP_ALL_REASONING if args.keep_reasoning else 0)
    if not examples:
        raise RuntimeError(f"no usable training sequences in {args.data} (read {n_read}, skipped {skipped})")
    n = len(examples)
    toks = [e["n_tokens"] for e in examples]
    log(f"data {args.data}: {n_read} games read, {n} kept, skipped {skipped}; tokens/game mean "
        f"{sum(toks) / n:.0f} max {max(toks)}; loss tokens/game mean {sum(e['n_loss_tokens'] for e in examples) / n:.0f}")
    total = total_steps(n, args.epochs, args.grad_accum, args.max_steps)
    log(f"plan: {args.epochs} epochs x {steps_per_epoch(n, args.grad_accum)} steps, max_steps {args.max_steps or '-'} "
        f"-> {total} optimizer steps, accumulation {args.grad_accum}, lr {args.lr}, warmup {args.warmup}, "
        f"time limit {args.time_limit_min or '-'} min")

    try:  # transformers 5 renamed torch_dtype to dtype
        model = AutoModelForCausalLM.from_pretrained(args.model, dtype=torch.float16, attn_implementation="sdpa")
    except TypeError:
        model = AutoModelForCausalLM.from_pretrained(args.model, torch_dtype=torch.float16, attn_implementation="sdpa")
    if next(model.parameters()).dtype != torch.float16:
        model.half()
    model.config.use_cache = False
    model.to("cuda")
    try:
        model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
    except TypeError:
        model.gradient_checkpointing_enable()
        model.enable_input_require_grads()
    disable_torchao_dispatch()
    cfg = LoraConfig(r=args.rank, lora_alpha=args.alpha, lora_dropout=args.dropout, target_modules=LORA_TARGETS,
                     bias="none", task_type="CAUSAL_LM")
    peft_model = get_peft_model(model, cfg)
    for p in peft_model.parameters():
        if p.requires_grad:
            p.data = p.data.float()  # fp32 adapter weights: the GradScaler cannot unscale fp16 gradients
    n_train = sum(p.numel() for p in peft_model.parameters() if p.requires_grad)
    log(f"LoRA r={args.rank} alpha={args.alpha} dropout={args.dropout}: {n_train / 1e6:.1f}M trainable parameters")
    inner = peft_model.get_base_model()  # the Qwen3ForCausalLM with the LoRA layers injected
    params = [p for p in peft_model.parameters() if p.requires_grad]
    opt = torch.optim.AdamW(params, lr=args.lr, weight_decay=0.0, betas=(0.9, 0.999))
    scaler = torch.amp.GradScaler("cuda")
    peft_model.train()

    meta = {"model": args.model, "data": str(args.data), "n_games_read": n_read, "n_games": n, "skipped": skipped,
            "keep_reasoning": bool(args.keep_reasoning), "total_steps": total, "args": {k: (str(v) if isinstance(v, Path) else v) for k, v in vars(args).items()},
            "stopped": None}
    step = 0
    skipped_steps = 0
    loss_tokens_seen = 0
    window = []  # per-game losses since the last log line
    deadline = t_start + 60 * args.time_limit_min if args.time_limit_min else None
    stop = False
    log_f.write(f"# start {time.strftime('%Y-%m-%dT%H:%M:%S')} model {args.model} games {n} total_steps {total}\n")

    def one_game(ex):
        ids = torch.tensor([ex["input_ids"]], device="cuda")
        labels = torch.tensor(ex["labels"], device="cuda")
        with torch.autocast("cuda", dtype=torch.float16):
            hidden = inner.model(input_ids=ids, use_cache=False).last_hidden_state[0]
        tgt = labels[1:]
        sel = tgt != -100
        h = hidden[:-1][sel]
        loss = chunked_loss(inner.lm_head, h, tgt[sel]) / sel.sum()
        return loss

    for epoch in range(1, args.epochs + 1):
        for grp in groups(epoch_order(n, epoch, args.seed), args.grad_accum):
            lr = lr_at(step, total, args.lr, args.warmup)
            for pg in opt.param_groups:
                pg["lr"] = lr
            opt.zero_grad(set_to_none=True)
            for gi in grp:
                loss = one_game(examples[gi])
                scaler.scale(loss / len(grp)).backward()
                window.append(float(loss.detach()))
                loss_tokens_seen += examples[gi]["n_loss_tokens"]
                if deadline and time.time() >= deadline:
                    stop = True
                    break
            if stop:
                meta["stopped"] = f"time limit {args.time_limit_min} min reached inside step {step + 1}"
                break  # the half-accumulated gradients are dropped
            scaler.unscale_(opt)
            gn = torch.nn.utils.clip_grad_norm_(params, 1.0)
            before = scaler.get_scale()
            scaler.step(opt)
            scaler.update()
            if scaler.get_scale() < before or not math.isfinite(float(gn)):
                skipped_steps += 1
            step += 1
            if step == 1 or step % args.log_every == 0 or step == total:
                bad = [x for x in window if not math.isfinite(x)]
                mean = sum(window) / len(window)
                log(log_line(step, total, epoch, mean, lr, loss_tokens_seen, time.time() - t_start, skipped_steps),
                    to_file=True)
                if bad:
                    log(f"WARNING: non-finite game losses in the last window ({len(bad)})", to_file=True)
                window = []
            if step >= total:
                break
            if deadline and time.time() >= deadline:
                stop = True
                meta["stopped"] = f"time limit {args.time_limit_min} min reached after step {step}"
                break
        if stop or step >= total:
            break
        peft_model.save_pretrained(out / f"epoch-{epoch}")
        log(f"saved {out / f'epoch-{epoch}'} at step {step}", to_file=True)
    if meta["stopped"] is None and step < steps_per_epoch(n, args.grad_accum) * args.epochs:
        meta["stopped"] = f"max_steps {args.max_steps} reached"
    peft_model.save_pretrained(out / "final")  # after a full run this equals epoch-<last>
    meta.update({"steps_done": step, "skipped_steps": skipped_steps, "minutes": (time.time() - t_start) / 60,
                 "loss_tokens_seen": loss_tokens_seen, "final_dir": str(out / "final"),
                 "peak_gpu_mem_gb": torch.cuda.max_memory_allocated() / 1e9,
                 "torch": torch.__version__})
    (out / "train_meta.json").write_text(json.dumps(meta, indent=2) + "\n")
    log(f"saved {out / 'final'}; {step} steps in {meta['minutes']:.1f} min; stopped: {meta['stopped']}", to_file=True)
    log_f.close()
    return meta


def parse_args(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="Qwen/Qwen3-1.7B")
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--grad-accum", type=int, default=8, help="games per optimizer step (batch size is 1 game)")
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--warmup", type=float, default=0.03)
    ap.add_argument("--rank", type=int, default=16)
    ap.add_argument("--alpha", type=int, default=32)
    ap.add_argument("--dropout", type=float, default=0.05)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--max-len", type=int, default=8192)
    ap.add_argument("--max-steps", type=int, default=0, help="stop after this many optimizer steps (smoke test)")
    ap.add_argument("--limit-games", type=int, default=0, help="use only the first N games (smoke test)")
    ap.add_argument("--time-limit-min", type=float, default=0, help="wall clock limit: stop cleanly and save")
    ap.add_argument("--log-every", type=int, default=20)
    ap.add_argument("--keep-reasoning", action="store_true",
                    help="render every assistant turn's reasoning_content as a <think> block (in the loss)")
    return ap.parse_args(argv)


def main(argv=None) -> int:
    os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
    args = parse_args(argv)
    run(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
