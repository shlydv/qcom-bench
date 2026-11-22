"""Score-versus-cost scatter for the benchmark, in the style of a model-comparison chart.

    .venv/bin/python scripts/plot_scatter.py [--data docs/qcom-bench-v0.json]

Reads the JSON next to this repo's docs/ and writes <name>.png (1600x900) and
<name>-square.png (1200x1200) beside it. matplotlib only.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D

SURFACE = "#fcfcfb"
INK = "#0b0b0b"
INK_2 = "#52514e"
MUTED = "#898781"
GRID = "#e1e0d9"
AXIS = "#c3c2b7"

X_TICKS = [0.3, 1, 3, 10]
X_LIM = (0.18, 14)
Y_TICKS = [0, 0.1, 0.2, 0.3, 0.4, 0.5]
Y_LIM = (-0.09, 0.52)


def money(v: float) -> str:
    return f"${v:.2f}" if v < 1 else f"${v:g}"


def draw(data: dict, out: Path, size_px: tuple, dpi: int = 200) -> None:
    w, h = size_px[0] / dpi, size_px[1] / dpi
    square = size_px[0] == size_px[1]
    plt.rcParams["font.family"] = ["Helvetica Neue", "Helvetica", "Arial", "DejaVu Sans"]
    fig = plt.figure(figsize=(w, h), dpi=dpi, facecolor=SURFACE)

    left, right = (0.105, 0.965) if not square else (0.14, 0.955)
    top = 0.76 if not square else 0.80
    bottom = 0.225 if not square else 0.17
    ax = fig.add_axes([left, bottom, right - left, top - bottom], facecolor=SURFACE)

    # title block: the bench name, one short line under it
    fig.text(left, 0.925 if not square else 0.94, data["title"], fontsize=27 if not square else 26,
             fontweight="bold", color=INK, ha="left", va="center")
    fig.text(left, 0.845 if not square else 0.885, data["subtitle"], fontsize=11.5, color=INK_2,
             ha="left", va="center")

    # recessive axes and grid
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
    ax.axhline(0, color=AXIS, linewidth=1.2, zorder=1)
    for side in ("top", "right", "left", "bottom"):
        ax.spines[side].set_visible(False)
    ax.tick_params(axis="both", length=0, labelsize=10, labelcolor=MUTED, pad=6)
    ax.set_xlabel(data["x_label"], fontsize=10.5, color=INK_2, labelpad=9)
    ax.set_ylabel(data["y_label"], fontsize=10.5, color=INK_2, labelpad=9)

    # which way is better
    ax.annotate("better", xy=(0.03, 0.96), xytext=(0.085, 0.85), xycoords="axes fraction",
                textcoords="axes fraction", fontsize=9.5, color=MUTED, ha="left", va="center",
                arrowprops=dict(arrowstyle="-|>", color=MUTED, linewidth=1.0, shrinkA=2, shrinkB=0))

    # points: family colour on the mark, names in ink
    fam = data["families"]
    for p in data["points"]:
        ax.scatter(p["cost_per_100"], p["score"], s=210, color=fam[p["family"]], edgecolors=SURFACE,
                   linewidths=2.0, zorder=3)
        side = p.get("label_side", "right")
        dx, dy, ha, va = {"right": (11, 0, "left", "center"), "left": (-11, 0, "right", "center"),
                          "below": (0, -13, "center", "top"), "above": (0, 13, "center", "bottom")}[side]
        ax.annotate(p["label"], xy=(p["cost_per_100"], p["score"]), xytext=(dx, dy),
                    textcoords="offset points", fontsize=11.5, fontweight="bold", color=INK,
                    ha=ha, va=va, zorder=4)

    # legend: one chip per family, text in ink
    handles = [Line2D([0], [0], marker="o", linestyle="", markersize=8.5, markerfacecolor=c,
                      markeredgecolor=SURFACE, markeredgewidth=1.2, label=name) for name, c in fam.items()]
    leg = fig.legend(handles=handles, loc="center right", bbox_to_anchor=(right + 0.005, 0.845 if not square else 0.885),
                     ncol=len(handles), frameon=False, fontsize=10.5, handletextpad=0.25, columnspacing=1.3,
                     borderaxespad=0)
    for t in leg.get_texts():
        t.set_color(INK_2)

    fig.text(left, 0.038 if not square else 0.03, data["footnote"], fontsize=8.6, color=MUTED, ha="left", va="center")
    fig.savefig(out, dpi=dpi, facecolor=SURFACE)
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
