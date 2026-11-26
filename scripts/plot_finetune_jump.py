"""The posted score-versus-cost chart with every model greyed out and one move drawn on it:
Qwen3-1.7B before and after fine-tuning. Taller than the posted chart and with smaller text, so
the cheap models on the left have room.

    .venv/bin/python scripts/plot_finetune_jump.py

Grey points and the "before" point: docs/qcom-bench-v0.json (the chart posted on 22 Nov; score =
mean over cases where a deal exists). The "after" point: docs/walk-away/numbers.json,
one_deal.nodeal.deal (second fine-tune, same metric, the deal cases among seeds 0..99). The cost
of the fine-tuned model was not measured; it is drawn at the untrained model's cost.
Writes docs/qcom-bench-finetune.png (1600x1200). matplotlib only.
"""
from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
from matplotlib.transforms import offset_copy

from plot_scatter import AXIS, BG, FONT, GRID, INK, INK_2, MUTED, X_TICKS, Y_TICKS, money, score_text

ROOT = Path(__file__).resolve().parent.parent
MOVED = "Qwen3-1.7B"
SIZE_PX = (1600, 1200)
X_LIM = (0.13, 42)                  # wider on the left than the posted chart: room for labels there
Y_LIM = (-0.07, 0.62)
LABEL_LEFT = {"Claude Haiku 5.5"}   # labels moved to the left of their dot, clear of the arrow
GREY_DOT = "#cdcdcd"
GREY_NAME = "#9a9a9a"
GREY_SCORE = "#b7b7b7"
HALO = [pe.withStroke(linewidth=3, foreground=BG)]


def load() -> dict:
    posted = json.loads((ROOT / "docs" / "qcom-bench-v0.json").read_text())
    nums = json.loads((ROOT / "docs" / "walk-away" / "numbers.json").read_text())
    after = nums["one_deal"]["nodeal"]["deal"]
    before = next(p for p in posted["points"] if p["label"] == MOVED)
    return {"posted": posted, "before": before, "after": {"score": after["mean"], "cases": after["n"]},
            "accent": posted["families"][before["family"]]}


def draw(d: dict, out: Path, dpi: int = 200) -> None:
    posted, accent = d["posted"], d["accent"]
    plt.rcParams["font.family"] = FONT
    fig = plt.figure(figsize=(SIZE_PX[0] / dpi, SIZE_PX[1] / dpi), dpi=dpi, facecolor=BG)
    left, right, bottom, top = 0.085, 0.965, 0.105, 0.885
    ax = fig.add_axes([left, bottom, right - left, top - bottom], facecolor=BG)
    fig.text(left, 0.945, posted["title"], fontsize=17, fontweight=700, color=INK, ha="left", va="center")

    ax.set_xscale("log")
    ax.set_xlim(*X_LIM)
    ax.set_ylim(*Y_LIM)
    ax.set_xticks(X_TICKS)
    ax.set_xticklabels([money(t) for t in X_TICKS])
    ax.set_xticks([], minor=True)
    ax.set_yticks(Y_TICKS)
    ax.set_yticklabels([f"{t:g}" for t in Y_TICKS])
    ax.grid(True, which="major", color=GRID, linewidth=0.7)
    ax.set_axisbelow(True)
    ax.axhline(0, color=AXIS, linewidth=0.9, zorder=1)
    for side in ("top", "right", "left", "bottom"):
        ax.spines[side].set_visible(False)
    ax.tick_params(axis="both", length=0, labelsize=8, labelcolor=MUTED, pad=5)
    ax.set_xlabel(posted["x_label"], fontsize=8.5, color=INK_2, labelpad=7)
    ax.set_ylabel(posted["y_label"], fontsize=8.5, color=INK_2, labelpad=7)

    # every other model, grey, where the posted chart had it
    for p in posted["points"]:
        if p["label"] == MOVED:
            continue
        x, y = p["cost_per_100"], p["score"]
        ax.scatter(x, y, s=62, color=GREY_DOT, edgecolors=BG, linewidths=1.2, zorder=3, clip_on=False)
        side = "left" if p["label"] in LABEL_LEFT else p.get("label_side", "right")
        dx, ha = (8, "left") if side == "right" else (-8, "right")
        ax.annotate(p["label"], xy=(x, y), xytext=(dx, 4.5), textcoords="offset points", fontsize=8.5,
                    color=GREY_NAME, ha=ha, va="center", zorder=5, path_effects=HALO)
        ax.annotate(score_text(y), xy=(x, y), xytext=(dx, -6), textcoords="offset points", fontsize=7.5,
                    color=GREY_SCORE, ha=ha, va="center", zorder=5, path_effects=HALO)

    # the move: same model, same place on the cost axis, before and after
    x, y0, y1 = d["before"]["cost_per_100"], d["before"]["score"], d["after"]["score"]
    below = offset_copy(ax.transData, fig=fig, y=-13, units="points")     # arrow head sits under the dot
    head_y = ax.transData.inverted().transform(below.transform((x, y1)))[1]
    ax.plot([x, x], [y0, head_y], color=accent, linewidth=2.0, linestyle=(0, (0.01, 2.3)),
            dash_capstyle="round", zorder=2)
    ax.plot([x], [y1], marker="^", markersize=6.5, color=accent, markeredgewidth=0, transform=below, zorder=4)
    ax.scatter(x, y0, s=70, facecolors=BG, edgecolors=accent, linewidths=1.8, zorder=4, clip_on=False)
    ax.scatter(x, y1, s=150, color=accent, edgecolors=BG, linewidths=1.5, zorder=6, clip_on=False)

    ax.annotate(MOVED, xy=(x, y0), xytext=(9, -1), textcoords="offset points", fontsize=9, fontweight=700,
                color=INK, ha="left", va="center", zorder=5, path_effects=HALO)
    ax.annotate(score_text(y0), xy=(x, y0), xytext=(9, -12), textcoords="offset points", fontsize=8,
                color=MUTED, ha="left", va="center", zorder=5, path_effects=HALO)
    ax.annotate("fine-tuned", xy=(x, y1), xytext=(-11, 5), textcoords="offset points", fontsize=9.5,
                fontweight=700, color=accent, ha="right", va="center", zorder=7, path_effects=HALO)
    ax.annotate(score_text(y1), xy=(x, y1), xytext=(-11, -7), textcoords="offset points", fontsize=9.5,
                fontweight=700, color=INK, ha="right", va="center", zorder=7, path_effects=HALO)

    fig.savefig(out, dpi=dpi, facecolor=BG)
    plt.close(fig)


def main() -> None:
    d = load()
    out = ROOT / "docs" / "qcom-bench-finetune.png"
    draw(d, out)
    print(f"{MOVED}: {d['before']['score']:+.3f} -> {d['after']['score']:+.3f} "
          f"(after: {d['after']['cases']} deal cases); wrote {out.name}")


if __name__ == "__main__":
    main()
