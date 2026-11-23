"""Merge a LoRA adapter into a copy of the base weights (fallback when `vllm serve` cannot load
adapters): python -m one_deal_training.merge --base Qwen/Qwen3-1.7B --adapter DIR --out DIR"""

import argparse
import sys


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--adapter", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    import torch
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer

    try:  # transformers 5 renamed torch_dtype to dtype
        model = AutoModelForCausalLM.from_pretrained(a.base, dtype=torch.float16)
    except TypeError:
        model = AutoModelForCausalLM.from_pretrained(a.base, torch_dtype=torch.float16)
    if next(model.parameters()).dtype != torch.float16:
        model.half()
    if torch.cuda.is_available():
        model.to("cuda")
    from .lora_train import disable_torchao_dispatch

    disable_torchao_dispatch()
    model = PeftModel.from_pretrained(model, a.adapter).merge_and_unload()
    model.save_pretrained(a.out, safe_serialization=True)
    AutoTokenizer.from_pretrained(a.base).save_pretrained(a.out)
    print(f"merged {a.adapter} into {a.base} -> {a.out}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
