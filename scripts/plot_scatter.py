"""Score-versus-cost scatter for the benchmark, dark theme, built for a social post.

    .venv/bin/python scripts/plot_scatter.py [--data docs/qcom-bench-v0.json]

Reads the JSON and writes <name>.png (1600x900) and <name>-square.png (1200x1200)
beside it. matplotlib and numpy only.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.colors import to_rgb
from matplotlib.lines import Line2D
from matplotlib.patches import FancyBboxPatch

BG_A = "#0b0d12"       # bottom right of the canvas
BG_B = "#161a25"       # top left of the canvas
INK = "#f0efec"
INK_2 = "#c3c2b7"
MUTED = "#8a8f9a"
GRID = (1, 1, 1, 0.07)
ZERO = (1, 1, 1, 0.22)
GLOW = "#199e70"       # the "better" corner

X_TICKS = [0.3, 1, 3, 10]
X_LIM = (0.2, 13)
Y_TICKS = [0, 0.1, 0.2, 0.3, 0.4, 0.5]
Y_LIM = (-0.085, 0.53)
FONT = ["Inter", "Helvetica Neue", "Arial", "DejaVu Sans"]


def money(v: float) -> str:
    return f"${v:.2f}" if v < 1 else f"${v:g}"


def score_text(v: float) -> str:
    return f"{v:.2f}".replace("-", "−")


def canvas_gradient(fig) -> None:
    """Soft diagonal gradient behind everything."""
    ax = fig.add_axes([0, 0, 1, 1], zorder=-10)
    n = 256
    yy, xx = np.mgrid[0:1:complex(n), 0:1:complex(n)]
    t = np.clip((xx + yy) / 2, 0, 1) ** 1.4          # 0 at top left, 1 at bottom right
    a, b = np.array(to_rgb(BG_B)), np.array(to_rgb(BG_A))
    img = a[None, None, :] * (1 - t[..., None]) + b[None, None, :] * t[..., None]
    ax.imshow(img, extent=[0, 1, 0, 1], origin="upper", aspect="auto", interpolation="bicubic")
    ax.set_axis_off()


def corner_glow(fig, rect, aspect) -> None:
    """A faint green wash centred on the plot's top-left corner (high score, low cost).
    Drawn over the whole canvas so it fades out with no visible edge."""
    ax = fig.add_axes([0, 0, 1, 1], zorder=0)
    n = 400
    yy, xx = np.mgrid[1:0:complex(n), 0:1:complex(n)]     # figure coordinates, y up
    cx, cy = rect[0], rect[1] + rect[3]
    d = np.sqrt(((xx - cx) * aspect) ** 2 + (yy - cy) ** 2)
    alpha = np.clip(1 - d / 0.62, 0, 1) ** 2.4 * 0.22
    rgba = np.zeros((n, n, 4))
    rgba[..., :3] = to_rgb(GLOW)
    rgba[..., 3] = alpha
    ax.imshow(rgba, extent=[0, 1, 0, 1], origin="upper", aspect="auto", interpolation="bicubic")
    ax.set_axis_off()


def draw(data: dict, out: Path, size_px: tuple, dpi: int = 200) -> None:
    w, h = size_px[0] / dpi, size_px[1] / dpi
    square = size_px[0] == size_px[1]
    plt.rcParams["font.family"] = FONT
    fig = plt.figure(figsize=(w, h), dpi=dpi)
    canvas_gradient(fig)

    left, right = (0.098, 0.958) if not square else (0.13, 0.948)
    top, bottom = (0.735, 0.225) if not square else (0.745, 0.17)
    rect = [left, bottom, right - left, top - bottom]
    corner_glow(fig, rect, w / h)
    ax = fig.add_axes(rect, zorder=1, facecolor="none")

    # ---- title block
    ty = 0.905 if not square else 0.925
    title = fig.text(left, ty, data["title"], fontsize=30 if not square else 28, fontweight=800,
                     color=INK, ha="left", va="center")
    fig.canvas.draw()
    bb = title.get_window_extent()
    tag_x = (bb.x1 + 0.018 * size_px[0]) / size_px[0]
    fig.text(tag_x, ty - 0.004, data.get("tag", "v0"), fontsize=10.5, fontweight=700, color=INK_2,
             ha="left", va="center",
             bbox=dict(boxstyle="round,pad=0.42,rounding_size=0.9", facecolor=(1, 1, 1, 0.07),
                       edgecolor=(1, 1, 1, 0.22), linewidth=0.8))
    fig.text(left, ty - (0.082 if not square else 0.058), data["subtitle"], fontsize=11.5, color=MUTED,
             ha="left", va="center")

    # ---- axes: quiet grid, no box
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
    ax.axhline(0, color=ZERO, linewidth=1.0, zorder=1)
    for side in ("top", "right", "left", "bottom"):
        ax.spines[side].set_visible(False)
    ax.tick_params(axis="both", length=0, labelsize=10, labelcolor=MUTED, pad=7)
    ax.set_xlabel(data["x_label"], fontsize=10.5, color=MUTED, labelpad=8)
    ax.set_ylabel(data["y_label"], fontsize=10.5, color=MUTED, labelpad=10)

    # ---- which way is better
    ax.annotate("", xy=(0.022, 0.955), xytext=(0.062, 0.865), xycoords="axes fraction",
                arrowprops=dict(arrowstyle="-|>", color=(0.55, 0.9, 0.75, 0.9), linewidth=1.2,
                                mutation_scale=11, shrinkA=0, shrinkB=0))
    ax.text(0.071, 0.85, "better", transform=ax.transAxes, fontsize=9.5, fontweight=600,
            color=(0.55, 0.9, 0.75, 0.9), ha="left", va="center")

    # ---- points: halo, core, name and score
    fam = data["families"]
    for p in data["points"]:
        c = fam[p["family"]]
        x, y = p["cost_per_100"], p["score"]
        for size, alpha in ((2600, 0.05), (1400, 0.09), (720, 0.16)):
            ax.scatter(x, y, s=size, color=c, alpha=alpha, linewidths=0, zorder=2, clip_on=False)
        ax.scatter(x, y, s=250, color=c, edgecolors=(1, 1, 1, 0.85), linewidths=1.3, zorder=3, clip_on=False)
        side = p.get("label_side", "right")
        dx, ha = (15, "left") if side == "right" else (-15, "right")
        dy = p.get("label_dy", 0)
        ax.annotate(p["label"], xy=(x, y), xytext=(dx, 5.5 + dy), textcoords="offset points",
                    fontsize=12.5, fontweight=700, color=INK, ha=ha, va="center", zorder=4)
        ax.annotate(score_text(y), xy=(x, y), xytext=(dx, -9.5 + dy), textcoords="offset points",
                    fontsize=10.5, fontweight=500, color=INK_2, ha=ha, va="center", zorder=4)

    # ---- legend chips, top right, level with the title
    handles = [Line2D([0], [0], marker="o", linestyle="", markersize=8, markerfacecolor=c,
                      markeredgecolor=(1, 1, 1, 0.85), markeredgewidth=0.9, label=name)
               for name, c in fam.items()]
    if square:   # no room beside the title: a row of its own under the subtitle
        loc, anchor = "center left", (left - 0.012, ty - 0.058 - 0.052)
    else:
        loc, anchor = "center right", (right + 0.004, ty - 0.004)
    leg = fig.legend(handles=handles, loc=loc, bbox_to_anchor=anchor,
                     ncol=len(handles), frameon=False, fontsize=10.5, handletextpad=0.2,
                     columnspacing=1.4, borderaxespad=0)
    for t in leg.get_texts():
        t.set_color(INK_2)

    fig.text(left, 0.045 if not square else 0.035, data["footnote"], fontsize=8.4, color=(1, 1, 1, 0.38),
             ha="left", va="center")
    fig.savefig(out, dpi=dpi)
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
