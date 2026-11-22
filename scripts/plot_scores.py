"""Plot one-deal negotiation scores as a social-post image.

Reads docs/results-2026-11-22.json (or --data) and writes a 1600x900 PNG and a
1200x1200 square PNG next to it.

    .venv/bin/python scripts/plot_scores.py
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA = ROOT / "docs" / "results-2026-11-22.json"

# Colours (dataviz skill reference palette, light mode).
SURFACE = "#fcfcfb"
INK = "#0b0b0b"
INK_2 = "#52514e"
MUTED = "#898781"
GRID = "#e1e0d9"
BASELINE = "#52514e"  # zero line: darker than the usual axis grey so it is visible
MODEL = "#2a78d6"  # categorical slot 1 (blue): the subject
REFERENCE = "#c3c2b7"  # muted grey: benchmarks

FONT = ["Helvetica Neue", "Helvetica", "Arial", "DejaVu Sans"]


def load(path: Path) -> dict:
    with path.open() as f:
        return json.load(f)


def _wrap(fig, renderer, text, width_px, **kw) -> str:
    """Greedy word wrap by measured pixel width."""
    lines, cur = [], ""
    for word in text.split(" "):  # split on plain spaces only, keep no-break spaces
        trial = f"{cur} {word}".strip()
        t = fig.text(0, 0, trial, **kw)
        w = t.get_window_extent(renderer).width
        t.remove()
        if w > width_px and cur:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    lines.append(cur)
    return "\n".join(lines)


def _halo() -> dict:
    """Surface-coloured backing so labels stay readable where the guide line passes."""
    return dict(boxstyle="square,pad=0.08", facecolor=SURFACE, edgecolor="none")


def _px(fig, renderer, text, **kw):
    t = fig.text(0, 0, text, **kw)
    bb = t.get_window_extent(renderer)
    t.remove()
    return bb.width, bb.height


def draw(data: dict, out: Path, width_px: int, height_px: int, square: bool) -> None:
    dpi = 100
    plt.rcParams["font.family"] = "sans-serif"
    plt.rcParams["font.sans-serif"] = FONT
    W, H = width_px, height_px
    fig = plt.figure(figsize=(W / dpi, H / dpi), dpi=dpi, facecolor=SURFACE)
    renderer = fig.canvas.get_renderer()

    # Sizes in points (1 pt = 100/72 px at dpi 100). At 350 px display width the
    # 1600 px image is scaled 0.22x: a 40 pt title is ~12 px tall on the phone.
    if square:
        margin, title_size, sub_size = 64, 42, 22
        label_size, val_size, case_size, foot_size = 22, 23, 18, 17
    else:
        margin, title_size, sub_size = 64, 40, 21
        label_size, val_size, case_size, foot_size = 22, 23, 17, 16
    inner = W - 2 * margin

    def fx(px):
        return px / W

    def fy(px):
        return px / H

    # Title block, top down.
    title_kw = dict(fontsize=title_size, fontweight="bold", color=INK, linespacing=1.12)
    sub_kw = dict(fontsize=sub_size, color=INK_2, linespacing=1.3)
    foot_kw = dict(fontsize=foot_size, color=MUTED, linespacing=1.3)
    title = _wrap(fig, renderer, data["title"], inner, **title_kw)
    sub = _wrap(fig, renderer, data["subtitle"], inner, **sub_kw)
    # Keep "1.0 = the" style fragments on one line.
    foot = _wrap(fig, renderer, data["footer"].replace(" = ", "\u00a0=\u00a0"), inner, **foot_kw)

    y = H - margin + 8
    tt = fig.text(fx(margin), fy(y), title, ha="left", va="top", **title_kw)
    y -= tt.get_window_extent(renderer).height + 14
    st = fig.text(fx(margin), fy(y), sub, ha="left", va="top", **sub_kw)
    y -= st.get_window_extent(renderer).height
    plot_top = y - 70  # room for the "half" label

    ft = fig.text(fx(margin), fy(margin - 16), foot, ha="left", va="bottom", **foot_kw)
    plot_bottom = margin - 16 + ft.get_window_extent(renderer).height + 70  # tick labels

    rows = data["rows"]
    above = square  # square layout: row labels sit above each bar, not beside it
    label_w = 0 if above else max(
        _px(fig, renderer, r["label"], fontsize=label_size,
            fontweight="semibold" if r["kind"] == "model" else "normal")[0]
        for r in rows
    )
    # Right room: what sticks out past the longest bar (the 1.00 reference).
    tail_w = (_px(fig, renderer, "1.00", fontsize=val_size, fontweight="bold")[0]
              + _px(fig, renderer, "2,000 cases", fontsize=case_size)[0] + 30)
    gap = 24
    xmin, xmax = -0.06, 1.0
    plot_left = margin + (0 if above else label_w + gap)
    plot_right = W - margin - tail_w

    ax = fig.add_axes([fx(plot_left), fy(plot_bottom), fx(plot_right - plot_left),
                       fy(plot_top - plot_bottom)], facecolor=SURFACE)
    ax.set_xlim(xmin, xmax)
    data_per_px = (xmax - xmin) / (plot_right - plot_left)

    # y positions top to bottom, with an extra gap before the reference block.
    ys, yy = [], 0.0
    for i, r in enumerate(rows):
        if i > 0 and r["kind"] != rows[i - 1]["kind"]:
            yy += 0.55
        ys.append(yy)
        yy += 1.0
    ax.set_ylim(ys[-1] + (0.5 if above else 0.6), ys[0] - (0.55 if above else 0.6))

    bar_h = 0.36 if above else 0.62
    for r, yv0 in zip(rows, ys):
        yv = yv0 + 0.2 if above else yv0
        colour = MODEL if r["kind"] == "model" else REFERENCE
        ax.barh(yv, r["score"], height=bar_h, color=colour, linewidth=0, zorder=3)

        # Direct labels: value (bold) + cases (small, muted), right of the bar end
        # (right of zero for the negative bar).
        val = f"{r['score']:.2f}".replace("-", "\u2212")
        x0 = max(r["score"], 0.0) + 10 * data_per_px
        vw = _px(fig, renderer, val, fontsize=val_size, fontweight="bold")[0]
        ax.text(x0, yv, val, va="center", ha="left", fontsize=val_size,
                fontweight="bold", color=INK, zorder=4, bbox=_halo())
        ax.text(x0 + (vw + 10) * data_per_px, yv, f"{r['cases']:,} cases", va="center",
                ha="left", fontsize=case_size, color=MUTED, zorder=4, clip_on=False, bbox=_halo())

        lx, ly, ha, va = ((10 * data_per_px, yv - bar_h / 2 - 0.07, "left", "bottom") if above
                          else (xmin - gap * data_per_px, yv, "right", "center"))
        ax.text(lx, ly, r["label"], va=va, ha=ha,
                fontsize=label_size,
                color=INK if r["kind"] == "model" else INK_2,
                fontweight="semibold" if r["kind"] == "model" else "normal",
                clip_on=False)

    # Zero line and the subtle "half" guide.
    ax.axvline(0, color=BASELINE, linewidth=2, zorder=5)
    ax.axvline(0.5, color=GRID, linewidth=1.5, zorder=1)
    ax.text(0.5, ys[0] - (0.6 if above else 0.65), "half", ha="center", va="bottom", fontsize=case_size,
            color=MUTED)

    ax.set_xticks([0, 0.25, 0.5, 0.75, 1.0])
    ax.set_xticklabels(["0", "0.25", "0.5", "0.75", "1.0"], fontsize=case_size, color=MUTED)
    ax.tick_params(axis="x", length=0, pad=10)
    ax.set_yticks([])
    for s in ax.spines.values():
        s.set_visible(False)
    ax.grid(False)

    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=dpi, facecolor=SURFACE)
    plt.close(fig)
    print(f"wrote {out}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data", type=Path, default=DEFAULT_DATA)
    args = p.parse_args()
    data = load(args.data)
    stem = args.data.with_name(args.data.stem.replace("results", "scores"))
    draw(data, stem.with_suffix(".png"), 1600, 900, square=False)
    draw(data, stem.with_name(stem.name + "-square.png"), 1200, 1200, square=True)


if __name__ == "__main__":
    main()
