#!/usr/bin/env python3
"""Build the fine-tuning sets from teacher games.

    python scripts/build_sft_data.py --runs runs/train-styles-inkling [more run dirs] \
        --out training/data/v1 --holdout-style impatient --keep 0.4 --rng 0

Writes filtered.jsonl, control.jsonl and stats.json to --out and prints the stratum table."""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from one_deal_training.sft_data import build, format_table  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--runs", nargs="+", required=True, help="teacher run folders (each has episodes.jsonl)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--holdout-style", default="impatient", help="style left out of training ('' = none)")
    ap.add_argument("--keep", type=float, default=0.4, help="share of each stratum kept (top by score)")
    ap.add_argument("--rng", type=int, default=0, help="seed of the random control draw")
    a = ap.parse_args(argv)
    stats = build(a.runs, a.out, holdout_style=a.holdout_style or None, keep=a.keep, rng=a.rng)
    print(format_table(stats))
    print(f"\nwrote {a.out}/filtered.jsonl, control.jsonl, stats.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
