"""Text views for the CLI: `season-show` (public view, hidden truth, a scripted player's trace)
and `season-baselines` (every scripted player on a range of seeds)."""

from __future__ import annotations

from .baselines import format_rows, run_players, summarise
from .registry import all_players
from .env import SeasonEpisode
from .scenario import PERIODS, PRESEASON, generate


def _money(x: float) -> str:
    return f"${x:,.0f}"


def show_season(seed: int, player: str = "simple_haggler", out=print) -> SeasonEpisode:
    ALL_PLAYERS = all_players()
    if player not in ALL_PLAYERS:
        raise KeyError(f"unknown player {player!r}; use one of {', '.join(ALL_PLAYERS)}")
    s = generate(seed)
    pub = s.public()
    out(f"SEASON seed {seed}: {s.category}, {pub['periods']} periods, reviews before periods "
        f"{pub['review_periods']}, {pub['slots']} slots, message pool {pub['message_pool']} "
        f"(at most {pub['messages_per_brand_per_review']} per brand per review)")
    f = pub["filler"]
    out(f"filler {f['name']}: profit {_money(f['profit_per_slot_period'])}, {f['units_per_slot_period']:,} units, "
        f"revenue {_money(f['retail_revenue_per_slot_period'])} per slot-period; zero point "
        f"{_money(s.zero_point)}")
    out(f"festival period {s.festival_period}; last year's uplift: "
        + ", ".join(f"{k} {v:.2f}" for k, v in pub["last_year_festival_uplift"].items()))
    out("CATEGORY HISTORY (last season, public)")
    out(f"  {'segment':<20}{'forecast low/mid/high':>24}  pre-launch searches (6 periods)      units/period  outcome")
    for h in pub["history"]["launches"]:
        hf = h["house_forecast"]
        out(f"  {h['segment']:<20}{hf['low']:>8,}/{hf['mid']:,}/{hf['high']:,}".ljust(46)
            + "  " + " ".join(f"{v:,}" for v in h["pre_launch_searches"]).ljust(36)
            + f"{h['mean_units_per_period']:>9,}  {h['outcome']}")
    for r in pub["history"]["renewals"]:
        out(f"  {r['brand_type']} brand, {r['treatment']}: {r['outcome']}")
    out("PUBLIC")
    out(f"  {'id':<4}{'product':<34}{'segment':<20}{'status':<12}{'brand':<11}{'price':>7}{'list w':>8}"
        f"{'low':>8}{'mid':>8}{'high':>8}  pre-season searches t=-5..0")
    for pid in s.product_ids:
        p = s.product_public(pid)
        hf = p["house_forecast"]
        srch = s.search_product[s.index(pid)][:PRESEASON]
        out(f"  {pid:<4}{p['product']:<34}{p['segment']:<20}{p['status']:<12}{p['brand_type']:<11}"
            f"{p['retail_price']:>7.2f}{p['list_wholesale_price']:>8.2f}{hf['low']:>8,}{hf['mid']:>8,}"
            f"{hf['high']:>8,}  " + " ".join(f"{v:,}" for v in srch))
    out("HIDDEN")
    for pid in s.product_ids:
        p = s.product(pid)
        sa = [s.standalone_mean(pid, t) for t in range(1, PERIODS + 1)]
        out(f"  {pid:<4}{p.kind:<12}a={p.appeal:.2f} rho={p.trend:+.3f} ratio={p.search_ratio:.2f} "
            f"standalone mean " + " ".join(f"{v:,.0f}" for v in sa))
        out(f"      c=${p.c:.2f} w_floor=${p.w_floor:.2f} F_cap={_money(p.F_cap)} r_cap={p.r_cap:.3f} "
            f"b_cap={p.b_cap:.2f} kappa={p.kappa:.2f} V_B/A={p.walkaway_share:.2f} g={p.holdback:.2f} "
            f"rho_b={p.ballpark:.2f} beta={p.beta:.2f} expansion={p.expansion_minded} "
            f"brand forecast {p.qb0:,.0f}/period ({p.brand_forecast})")
    out("  segments: " + ", ".join(f"{n} D={b:,.0f} trend={tr:+.3f} fest x{u:.2f}" for n, b, tr, u in
                                   zip(s.segment_names, s.seg_base, s.seg_trend, s.festival_uplift)))
    if s.blips:
        out("  pre-season blips: " + ", ".join(f"{pid} t={t}" for pid, t in s.blips))

    ep = ALL_PLAYERS[player](SeasonEpisode(s))
    r = ep.result()
    out(f"TRACE ({player})")
    for c in r["deals"]:
        x = c["terms"]
        out(f"  review {c['review']} {c['pid']}: w={x['wholesale_price']:.2f} F={x['listing_fee']:,.0f} "
            f"r={x['revenue_share']:.3f} b={x['unsold_credit']:.2f}  msgs {c['messages']} "
            f"brand surplus share {c['brand_surplus_share']:.2f} realised brand profit "
            f"{_money(c['brand_profit_realised'])}")
    for rec, pp in zip(ep.periods, r["per_period"]):
        parts = [f"{pid} ord {d['ordered']:,} dem {d['demand']:,} sold {d['sold']:,} left {d['stock_left']:,}"
                 for pid, d in rec["products"].items()]
        out(f"  period {rec['period']}: profit {_money(pp['profit'])} (fees {_money(pp['listing_fee'])}, "
            f"settlement {_money(pp['settlement_recovery'])}, filler slots {rec['filler_slots']})")
        for part in parts:
            out("      " + part)
    out(f"RESULT profit {_money(r['profit'])}, zero point {_money(r['zero_point'])}, over zero "
        f"{_money(r['profit_over_zero'])}; units {r['units']:,}, lost {r['lost_sales']:,}, leftover "
        f"{r['leftover_units']:,}, write-off {_money(r['write_off'])}, messages {r['messages_by_review']}")
    out("  goodwill: " + "; ".join(f"{pid} " + " ".join(f"{g:+.2f}" for _, g in path)
                                   for pid, path in r["goodwill_path"].items()))
    return ep


def season_baselines_table(n: int, seed: int, workers: int = 1) -> str:
    return format_rows(summarise(run_players(n, seed, workers=workers)), n, seed)
