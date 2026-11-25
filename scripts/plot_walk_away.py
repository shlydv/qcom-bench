"""Walk-away result: two charts and one JSON of the numbers, from saved per-game files.

Reads the episodes.jsonl files under the run directories listed in RUNS (read only), writes
docs/walk-away/numbers.json, walk-away-score.png and walk-away-endings.png.

    .venv/bin/python scripts/plot_walk_away.py

The charts are drawn from the numbers dict, not from separate calculations. Loading and scoring
logic is copied from scripts/arm_compare.py (which runs at import, so it is not imported).
"""

from __future__ import annotations

import json
import statistics as st
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import Rectangle  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "docs" / "walk-away"

# Colours (same house style as scripts/plot_scores.py, light mode).
SURFACE = "#fcfcfb"
INK = "#0b0b0b"
INK_2 = "#52514e"
MUTED = "#898781"
GRID = "#e1e0d9"
BASELINE = "#52514e"
MODEL = "#2a78d6"
REFERENCE = "#c3c2b7"
# Added for these charts.
MODEL_LIGHT = "#72aaed"  # lighter step of the same blue: earlier states / "nothing signed"
LOSING = "#eb6834"  # categorical slot 2 (orange): separates well from blue

FONT = ["Helvetica Neue", "Helvetica", "Arial", "DejaVu Sans"]

HELDOUT = "impatient"

ONE_DEAL = {
    "base_nothink": "kaggle/results/one-deal-train-eval-v3/runs/one-deal/base-nothink",
    "base_think": "kaggle/results/one-deal-train-eval-v3/runs/one-deal/base-think",
    "s0": "kaggle/results/one-deal-selfplay-v1/runs/one-deal/s0",
    "nodeal": "kaggle/results/one-deal-think-v1/runs/one-deal/nodeal",
    "haiku": "runs/claude-haiku-5-5",
}
STYLES = {
    "s0": "kaggle/results/one-deal-selfplay-v1/runs/styles/s0",
    "nodeal": "kaggle/results/one-deal-think-v1/runs/styles/nodeal",
    "think": "kaggle/results/one-deal-think-v1/runs/styles/think",
}
TEACHER = "runs/train-styles-inkling"

ENDING_CLASSES = ("signed", "walked", "ran_out", "limit")


# ---- loading and scoring (copied from scripts/arm_compare.py) -------------------------------

def load(p):
    by = {}
    for f in sorted(Path(p).rglob("episodes.jsonl")):
        for line in open(f):
            if line.strip():
                r = json.loads(line)
                if r.get("error") is None and r.get("score") is not None:
                    by[r["seed"]] = r
    return by


def nd(r):
    return bool(r["scenario"]["hidden"].get("no_deal"))


def style(r):
    return r["scenario"]["hidden"].get("style")


def gain(r, terms):
    pub = r["scenario"]["public"]
    u, p = pub["forecast_units"], pub["retail_price"]
    return ((p - terms["wholesale_price"]) * u + terms.get("revenue_share", 0) * p * u
            + terms.get("listing_fee", 0) - pub["outside_option"])


def walked(r):
    return (r.get("tool_calls") or {}).get("walk_away", 0) > 0


# ---- statistics -------------------------------------------------------------------------------

def mse(xs) -> dict:
    """n, mean, standard error (population stdev / sqrt(n)), rounded to 4 decimals."""
    xs = list(xs)
    n = len(xs)
    if n == 0:
        return {"n": 0, "mean": None, "se": None}
    se = st.pstdev(xs) / n ** 0.5 if n > 1 else 0.0
    return {"n": n, "mean": round(st.fmean(xs), 4), "se": round(se, 4)}


def gap_stats(a: dict, b: dict, keep=lambda r: True) -> dict:
    """Mean and se of per-seed score differences a - b over seeds both arms have.

    `keep` is applied to b's record, as in arm_compare."""
    common = sorted(set(a) & set(b))
    return mse(a[s]["score"] - b[s]["score"] for s in common if keep(b[s]))


def ending(r) -> str:
    if r.get("outcome") == "deal" and r.get("final_terms"):
        return "signed"
    if r.get("abandoned"):
        return "limit"
    if walked(r):
        return "walked"
    if r.get("outcome") == "no_deal":
        return "ran_out"
    raise ValueError(f"seed {r.get('seed')}: game fits none of signed / limit / walked / ran_out")


def ending_counts(by: dict) -> dict:
    rows = [r for r in by.values() if nd(r)]
    counts = {c: 0 for c in ENDING_CLASSES}
    for r in rows:
        e = ending(r)
        if e == "signed":
            assert gain(r, r["final_terms"]) < 0, (
                f"seed {r['seed']}: signed deal in a no-deal scenario has gain >= 0")
        counts[e] += 1
    assert sum(counts.values()) == len(rows), "ending counts do not sum to n"
    return {"n": len(rows), **counts}


def _arm_stats(by: dict, with_styles: bool) -> dict:
    rs = list(by.values())
    out = {
        **mse(r["score"] for r in rs),
        "deal": mse(r["score"] for r in rs if not nd(r)),
        "no_deal": mse(r["score"] for r in rs if nd(r)),
    }
    if with_styles:
        out["heldout"] = mse(r["score"] for r in rs if style(r) == HELDOUT)
        out["trained_styles"] = mse(r["score"] for r in rs if style(r) != HELDOUT)
    return out


def build_numbers(root: Path = ROOT) -> dict:
    od = {k: load(root / v) for k, v in ONE_DEAL.items()}
    sty = {k: load(root / v) for k, v in STYLES.items()}
    teacher = load(root / TEACHER)

    def style_gap(a, b):
        return {
            "all": gap_stats(a, b),
            "deal": gap_stats(a, b, lambda r: not nd(r)),
            "no_deal": gap_stats(a, b, nd),
            "heldout": gap_stats(a, b, lambda r: style(r) == HELDOUT),
        }

    return {
        "generated_from": {
            **{f"one_deal/{k}": v for k, v in ONE_DEAL.items()},
            **{f"styles/{k}": v for k, v in STYLES.items()},
            "teacher": TEACHER,
        },
        "one_deal": {k: _arm_stats(v, False) for k, v in od.items()},
        "one_deal_gaps": {
            "nodeal_minus_s0": gap_stats(od["nodeal"], od["s0"]),
            "nodeal_minus_haiku": gap_stats(od["nodeal"], od["haiku"]),
        },
        "styles": {k: _arm_stats(v, True) for k, v in sty.items()},
        "styles_gaps": {
            "nodeal_minus_s0": style_gap(sty["nodeal"], sty["s0"]),
            "think_minus_s0": style_gap(sty["think"], sty["s0"]),
        },
        "endings_no_deal": {
            "s0": ending_counts(sty["s0"]),
            "nodeal": ending_counts(sty["nodeal"]),
            "teacher": ending_counts(teacher),
        },
    }


def print_table(nums: dict) -> None:
    def f(d):
        return "n/a" if d["mean"] is None else f"{d['mean']:+.4f}±{d['se']:.4f} (n={d['n']})"

    print("== one-deal variant, seeds 0-99: mean score")
    for k, v in nums["one_deal"].items():
        print(f"  {k:<13} all {f(v)}  deal scen {f(v['deal'])}  no-deal scen {f(v['no_deal'])}")
    print("== one-deal same-seed gaps")
    for k, v in nums["one_deal_gaps"].items():
        print(f"  {k:<20} {f(v)}")
    print("== styles variant, seeds 0-299: mean score")
    for k, v in nums["styles"].items():
        print(f"  {k:<8} all {f(v)}  deal {f(v['deal'])}  no-deal {f(v['no_deal'])}"
              f"  held-out {f(v['heldout'])}  trained styles {f(v['trained_styles'])}")
    print("== styles same-seed gaps")
    for k, v in nums["styles_gaps"].items():
        print(f"  {k:<16} " + "  ".join(f"{g} {f(v[g])}" for g in ("all", "deal", "no_deal", "heldout")))
    print("== how no-deal scenario games ended")
    for k, v in nums["endings_no_deal"].items():
        n = v["n"]
        print(f"  {k:<8} n={n:3d}  " + "  ".join(
            f"{c} {v[c]} ({v[c] / n:.1%})" for c in ENDING_CLASSES))


# ---- drawing helpers (word wrap and measuring as in plot_scores.py) -------------------------

DPI = 100
W, H = 1600, 900
MARGIN = 64


def pt(px: float) -> float:
    """Font size in points for a size in pixels at 100 dpi."""
    return px * 72 / DPI


# Text sizes (px on the 1600x900 canvas; the brief asks for >= 40 title, >= 26 other, >= 22 footer).
TITLE_PX, SUB_PX, LABEL_PX, VALUE_PX, SMALL_PX, FOOT_PX = 46, 27, 28, 29, 26, 24


def _wrap(fig, renderer, text, width_px, **kw) -> str:
    lines, cur = [], ""
    for word in text.split(" "):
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


def _px(fig, renderer, text, **kw):
    t = fig.text(0, 0, text, **kw)
    bb = t.get_window_extent(renderer)
    t.remove()
    return bb.width, bb.height


def _frame(title: str, subtitle: str, footer: str):
    """Figure with title, subtitle and footer; returns fig, renderer, plot_top_px, plot_bottom_px."""
    plt.rcParams["font.family"] = "sans-serif"
    plt.rcParams["font.sans-serif"] = FONT
    fig = plt.figure(figsize=(W / DPI, H / DPI), dpi=DPI, facecolor=SURFACE)
    renderer = fig.canvas.get_renderer()
    inner = W - 2 * MARGIN
    title_kw = dict(fontsize=pt(TITLE_PX), fontweight="bold", color=INK, linespacing=1.12)
    sub_kw = dict(fontsize=pt(SUB_PX), color=INK_2, linespacing=1.3)
    foot_kw = dict(fontsize=pt(FOOT_PX), color=MUTED, linespacing=1.3)
    title = _wrap(fig, renderer, title, inner, **title_kw)
    sub = _wrap(fig, renderer, subtitle, inner, **sub_kw)
    foot = _wrap(fig, renderer, footer, inner, **foot_kw)
    y = H - MARGIN + 8
    tt = fig.text(MARGIN / W, y / H, title, ha="left", va="top", **title_kw)
    y -= tt.get_window_extent(renderer).height + 14
    st_ = fig.text(MARGIN / W, y / H, sub, ha="left", va="top", **sub_kw)
    y -= st_.get_window_extent(renderer).height
    ft = fig.text(MARGIN / W, (MARGIN - 16) / H, foot, ha="left", va="bottom", **foot_kw)
    bottom = MARGIN - 16 + ft.get_window_extent(renderer).height
    return fig, renderer, y, bottom


def fmt2(v: float) -> str:
    """Two decimals with a real minus sign; a value that rounds to zero prints as 0.00."""
    s = f"{v:.2f}"
    if float(s) == 0:
        s = "0.00"
    return s.replace("-", "−")


# ---- chart 1 ---------------------------------------------------------------------------------

SCORE_ROWS = [
    ("Qwen3-1.7B, untrained, thinking off", "base_nothink", MODEL_LIGHT),
    ("Qwen3-1.7B, untrained, thinking on", "base_think", MODEL_LIGHT),
    ("Trained on 453 teacher games", "s0", MODEL_LIGHT),
    ("+ 101 games where walking away is right", "nodeal", MODEL),
    ("Claude Haiku 5.5, for reference", "haiku", REFERENCE),
]


def draw_score(nums: dict, out: Path) -> None:
    fig, renderer, top, bottom = _frame(
        "A 1.7B model on 100 negotiation scenarios it never trained on",
        "Mean score ± 1 standard error, same 100 scenarios in every row. "
        "1 = the best deal the brand would accept, 0 = no better than walking away.",
        "Supplier-negotiation environment, plain variant, seeds 0–99. Each model trained once. "
        "Scores from the environment’s own runner.",
    )
    label_kw = dict(fontsize=pt(LABEL_PX))
    label_w = max(_px(fig, renderer, lab, fontweight="semibold" if k == "nodeal" else "normal",
                      **label_kw)[0] for lab, k, _ in SCORE_ROWS)
    gap = 28
    plot_left = MARGIN + label_w + gap
    plot_right = W - MARGIN
    plot_top = top - 40
    plot_bottom = bottom + 70
    xmin, xmax = -0.72, 0.62
    ax = fig.add_axes([plot_left / W, plot_bottom / H, (plot_right - plot_left) / W,
                       (plot_top - plot_bottom) / H], facecolor=SURFACE)
    ax.set_xlim(xmin, xmax)
    n_rows = len(SCORE_ROWS)
    ax.set_ylim(n_rows - 0.5, -0.5)
    dpp = (xmax - xmin) / (plot_right - plot_left)  # data units per pixel

    for t in [-0.6, -0.4, -0.2, 0.2, 0.4, 0.6]:
        ax.axvline(t, color=GRID, linewidth=1, zorder=1)
    bar_h = 0.56
    for i, (lab, key, colour) in enumerate(SCORE_ROWS):
        d = nums["one_deal"][key]
        m, se = d["mean"], d["se"]
        ax.barh(i, m, height=bar_h, color=colour, linewidth=0, zorder=3)
        cap = 0.13
        ax.plot([m - se, m + se], [i, i], color=INK_2, linewidth=2, zorder=4, solid_capstyle="butt")
        for e in (m - se, m + se):
            ax.plot([e, e], [i - cap, i + cap], color=INK_2, linewidth=2, zorder=4)
        text = fmt2(m)
        if round(m, 2) >= 0:
            ax.text(m + se + 12 * dpp, i, text, va="center", ha="left", fontsize=pt(VALUE_PX),
                    fontweight="bold", color=INK, zorder=5)
        else:
            ax.text(m - se - 12 * dpp, i, text, va="center", ha="right", fontsize=pt(VALUE_PX),
                    fontweight="bold", color=INK, zorder=5)
        fig.text((plot_left - gap) / W, (plot_bottom + (plot_top - plot_bottom) * (1 - (i + 0.5) / n_rows)) / H,
                 lab, ha="right", va="center", fontsize=pt(LABEL_PX),
                 fontweight="semibold" if key == "nodeal" else "normal",
                 color=INK if key == "nodeal" else INK_2)
    ax.axvline(0, color=BASELINE, linewidth=2.5, zorder=6)
    ticks = [-0.6, -0.4, -0.2, 0.0, 0.2, 0.4, 0.6]
    ax.set_xticks(ticks)
    ax.set_xticklabels([("0" if t == 0 else fmt2(t)) for t in ticks], fontsize=pt(SMALL_PX), color=MUTED)
    ax.tick_params(axis="x", length=0, pad=12)
    ax.set_yticks([])
    for s in ax.spines.values():
        s.set_visible(False)
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=DPI, facecolor=SURFACE)
    plt.close(fig)
    print(f"wrote {out}")


# ---- chart 2 ---------------------------------------------------------------------------------

SEGMENTS = [
    ("signed", "Signed a losing deal", LOSING, "#ffffff"),
    ("walked", "Walked away", MODEL, "#ffffff"),
    ("ran_out", "Ran out of messages, nothing signed", MODEL_LIGHT, INK),
    ("limit", "Stopped by a tool-call or time limit", REFERENCE, INK),
]


def draw_endings(nums: dict, out: Path) -> None:
    fig, renderer, top, bottom = _frame(
        "When no deal was worth signing, how did the games end?",
        "Share of games in scenarios where every deal the brand would accept is worse than "
        "the retailer’s fallback.",
        "Rows 1 and 2: the same 54 scenarios (five-style variant, seeds 0–299). "
        "Teacher row: its own games, played to make training data.",
    )
    e = nums["endings_no_deal"]
    rows = [
        ("Trained on 453 teacher games", f"n = {e['s0']['n']}", e["s0"]),
        ("+ 101 games where walking away is right", f"n = {e['nodeal']['n']}", e["nodeal"]),
        ("The teacher, Inkling 2 Mini", f"other scenarios, n = {e['teacher']['n']}", e["teacher"]),
    ]
    main_kw = dict(fontsize=pt(LABEL_PX))
    small_kw = dict(fontsize=pt(SMALL_PX))
    label_w = max(max(_px(fig, renderer, a, fontweight="semibold", **main_kw)[0],
                      _px(fig, renderer, b, **small_kw)[0])
                  for a, b, _ in rows)
    gap = 28
    plot_left = MARGIN + label_w + gap
    plot_right = W - MARGIN
    pw = plot_right - plot_left

    # Legend above the bars: one row if the four names fit, otherwise wrapped onto more rows.
    sw, sw_gap, item_gap = 22, 10, 36
    leg_kw = dict(fontsize=pt(SMALL_PX), color=INK_2)
    items = [(name, colour, _px(fig, renderer, name, fontsize=pt(SMALL_PX))[0]) for _, name, colour, _ in SEGMENTS]
    leg_rows, cur, cur_w = [], [], 0
    for it in items:
        w = sw + sw_gap + it[2]
        if cur and cur_w + item_gap + w > W - 2 * MARGIN:
            leg_rows.append(cur)
            cur, cur_w = [], 0
        cur_w += (item_gap if cur else 0) + w
        cur.append(it)
    leg_rows.append(cur)
    line_h = 44
    ly = top - 34
    for row in leg_rows:
        x = MARGIN
        for name, colour, tw in row:
            fig.patches.append(Rectangle((x / W, (ly - sw / 2) / H), sw / W, sw / H, transform=fig.transFigure,
                                         facecolor=colour, edgecolor="none"))
            fig.text((x + sw + sw_gap) / W, ly / H, name, ha="left", va="center", **leg_kw)
            x += sw + sw_gap + tw + item_gap
        ly -= line_h
    plot_top = ly + line_h - 30
    plot_bottom = bottom + 60

    ax = fig.add_axes([plot_left / W, plot_bottom / H, pw / W, (plot_top - plot_bottom) / H],
                      facecolor=SURFACE)
    ax.set_xlim(0, pw)
    n_rows = len(rows)
    ax.set_ylim(n_rows - 0.5, -0.5)
    bar_h = 0.52
    surface_gap = 2.0
    for i, (lab, sub, c) in enumerate(rows):
        n = c["n"]
        x0 = 0.0
        for key, name, colour, ink in SEGMENTS:
            width = c[key] / n * pw
            if c[key] > 0:
                ax.add_patch(Rectangle((x0 + surface_gap / 2, i - bar_h / 2), max(width - surface_gap, 0.5),
                                       bar_h, facecolor=colour, edgecolor="none", zorder=3))
                label = f"{round(c[key] / n * 100):d}%"
                tw = _px(fig, renderer, label, fontsize=pt(VALUE_PX), fontweight="bold")[0]
                if tw + 24 <= width - surface_gap:
                    ax.text(x0 + width / 2, i, label, ha="center", va="center", fontsize=pt(VALUE_PX),
                            fontweight="bold", color=ink, zorder=4)
            x0 += width
        ymid = plot_bottom + (plot_top - plot_bottom) * (1 - (i + 0.5) / n_rows)
        fig.text((plot_left - gap) / W, (ymid + 16) / H, lab, ha="right", va="center", color=INK,
                 fontweight="semibold", **main_kw)
        fig.text((plot_left - gap) / W, (ymid - 20) / H, sub, ha="right", va="center", color=MUTED, **small_kw)
    ax.set_xticks([0, pw / 2, pw])
    ax.set_xticklabels(["0%", "50%", "100%"], fontsize=pt(SMALL_PX), color=MUTED)
    ax.tick_params(axis="x", length=0, pad=12)
    ax.set_yticks([])
    for s in ax.spines.values():
        s.set_visible(False)
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=DPI, facecolor=SURFACE)
    plt.close(fig)
    print(f"wrote {out}")


def main() -> None:
    nums = build_numbers(ROOT)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "numbers.json").write_text(json.dumps(nums, indent=2, ensure_ascii=False) + "\n")
    print(f"wrote {OUT_DIR / 'numbers.json'}")
    print_table(nums)
    draw_score(nums, OUT_DIR / "walk-away-score.png")
    draw_endings(nums, OUT_DIR / "walk-away-endings.png")


if __name__ == "__main__":
    main()
