"""Score-versus-cost scatter for the benchmark. Plain and light.

    .venv/bin/python scripts/plot_scatter.py [--data docs/qcom-bench-v0.json]

Reads the JSON and writes <name>.png (1600x900) and <name>-square.png (1200x1200)
beside it. matplotlib only.
"""
from __future__ import annotations

import argparse
import json
import textwrap
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D

BG = "#ffffff"
INK = "#111111"
INK_2 = "#555555"
MUTED = "#8c8c8c"
GRID = "#ececec"
AXIS = "#cfcfcf"

X_TICKS = [0.3, 1, 3, 10, 30]
X_LIM = (0.22, 42)
Y_TICKS = [0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6]
Y_LIM = (-0.07, 0.64)
FONT = ["Inter", "Helvetica Neue", "Arial", "DejaVu Sans"]


def money(v: float) -> str:
    return f"${v:.2f}" if v < 1 else f"${v:g}"


def score_text(v: float) -> str:
    return f"{v:.2f}".replace("-", "−")


def draw(data: dict, out: Path, size_px: tuple, dpi: int = 200) -> None:
    w, h = size_px[0] / dpi, size_px[1] / dpi
    square = size_px[0] == size_px[1]
    plt.rcParams["font.family"] = FONT
    fig = plt.figure(figsize=(w, h), dpi=dpi, facecolor=BG)

    left, right = (0.085, 0.965) if not square else (0.115, 0.955)
    has_sub, has_note = bool(data.get("subtitle")), bool(data.get("footnote"))
    top, bottom = (0.80, 0.20) if not square else (0.80, 0.18)
    if not has_sub:
        top = 0.83 if not square else 0.84
    if not has_note:
        bottom = 0.15 if not square else 0.115
    ax = fig.add_axes([left, bottom, right - left, top - bottom], facecolor=BG)

    # title, one quiet line under it
    ty = 0.925 if not square else 0.94
    fig.text(left, ty, data["title"], fontsize=20, fontweight=700, color=INK, ha="left", va="center")
    if has_sub:
        fig.text(left, ty - (0.062 if not square else 0.045), data["subtitle"], fontsize=10.5,
                 color=MUTED, ha="left", va="center")

    # axes
    ax.set_xscale("log")
    ax.set_xlim(*X_LIM)
    ax.set_ylim(*Y_LIM)
    ax.set_xticks(X_TICKS)
    ax.set_xticklabels([money(t) for t in X_TICKS])
    ax.set_xticks([], minor=True)
    ax.set_yticks(Y_TICKS)
    ax.set_yticklabels([f"{t:g}" for t in Y_TICKS])
    ax.grid(True, which="major", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    ax.axhline(0, color=AXIS, linewidth=1.0, zorder=1)
    for side in ("top", "right", "left", "bottom"):
        ax.spines[side].set_visible(False)
    ax.tick_params(axis="both", length=0, labelsize=9.5, labelcolor=MUTED, pad=6)
    ax.set_xlabel(data["x_label"], fontsize=10, color=INK_2, labelpad=8)
    ax.set_ylabel(data["y_label"], fontsize=10, color=INK_2, labelpad=8)

    # points and labels
    fam = data["families"]
    for p in data["points"]:
        x, y = p["cost_per_100"], p["score"]
        ax.scatter(x, y, s=120, color=fam[p["family"]], edgecolors=BG, linewidths=1.5, zorder=3, clip_on=False)
        side = p.get("label_side", "right")
        dx, ha = (10, "left") if side == "right" else (-10, "right")
        dy = p.get("label_dy", 0)
        ax.annotate(p["label"], xy=(x, y), xytext=(dx, 5 + dy), textcoords="offset points",
                    fontsize=11, fontweight=600, color=INK, ha=ha, va="center", zorder=4)
        ax.annotate(score_text(y), xy=(x, y), xytext=(dx, -8 + dy), textcoords="offset points",
                    fontsize=9.5, color=MUTED, ha=ha, va="center", zorder=4)

    # legend
    handles = [Line2D([0], [0], marker="o", linestyle="", markersize=6.5, markerfacecolor=c,
                      markeredgecolor=BG, markeredgewidth=0.8, label=name) for name, c in fam.items()]
    if square:
        loc, anchor = "center left", (left - 0.012, ty - (0.09 if has_sub else 0.052))
    else:
        loc, anchor = "center right", (right + 0.004, ty - (0.03 if has_sub else 0.005))
    leg = fig.legend(handles=handles, loc=loc, bbox_to_anchor=anchor, ncol=len(handles), frameon=False,
                     fontsize=10, handletextpad=0.2, columnspacing=1.3, borderaxespad=0)
    for t in leg.get_texts():
        t.set_color(INK_2)

    if has_note:
        note = data["footnote"] if not square else textwrap.fill(data["footnote"], 74)
        fig.text(left, 0.045 if not square else 0.042, note, fontsize=8.2, color=MUTED,
                 ha="left", va="center", linespacing=1.35)
    fig.savefig(out, dpi=dpi, facecolor=BG)
    plt.close(fig)


def main() -> None:
    root = Path(__file__).resolve().parent.parent
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(root / "docs" / "qcom-bench-v0.json"))
    args = ap.parse_args()
    src = Path(args.data)
    data = json.loads(src.read_text())
    draw(data, src.with_suffix(".png"), (1600, 900))
    draw(data, src.with_name(src.stem + "-square.png"), (1200, 1200))
    print("wrote", src.with_suffix(".png").name, "and", src.stem + "-square.png")


if __name__ == "__main__":
    main()
