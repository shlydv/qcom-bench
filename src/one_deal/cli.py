"""Command line: baselines table, human play, show brief, agent run and run report."""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
from urllib.parse import urlparse

from .agent import (DEFAULT_ENV, DEFAULT_MAX_TOOL_CALLS, SEASON_MAX_TOOL_CALLS, DEFAULT_PASSTHROUGH, ENV_API_KEY, ENV_BASE_URL, ENV_MODEL,
                    ENVS, HttpChatClient, ScriptedChatClient)
from .baselines import BASELINES
from .env import Episode
from .runs import EnvMismatch, load_records, record_env, report, run_many
from .scenario import generate

DEFAULT_MAX_TOKENS = 2048
# DeepSeek counts thinking tokens toward max_tokens, so its default is larger
HOST_MAX_TOKENS = {"api.deepseek.com": 8192}


def default_max_tokens(base_url) -> int:
    host = (urlparse(base_url or "").hostname or "").lower()
    return HOST_MAX_TOKENS.get(host, DEFAULT_MAX_TOKENS)


def run_baselines(n: int, seed: int):
    scenarios = [generate(seed + i) for i in range(n)]
    rows = []
    for name, fn in BASELINES.items():
        scores, deals, inst_deal, inst_nodeal = [], 0, [], []
        early, stalled = 0, 0
        by_fc = {"optimistic": [], "pessimistic": [], "near": []}
        for s in scenarios:
            ep = fn(Episode(s))
            sc = ep.score()
            scores.append(sc)
            deals += ep.deal is not None
            early += ep.deal is not None and ep.k < s.K
            stalled += any(i["kind"] == "stall" for i in ep.infos)
            (inst_deal if s.U_R_star - s.V_R > 0 else inst_nodeal).append(sc)
            by_fc[s.forecast].append(sc)
        mean = lambda xs: statistics.fmean(xs) if xs else float("nan")
        rows.append({
            "baseline": name, "mean": mean(scores), "median": statistics.median(scores),
            "deal_rate": deals / n, "early": early / deals if deals else float("nan"),
            "stalled": stalled / n, "share_neg": sum(x < 0 for x in scores) / n,
            "mean_deal_inst": mean(inst_deal), "mean_nodeal_inst": mean(inst_nodeal),
            "opt": mean(by_fc["optimistic"]), "pess": mean(by_fc["pessimistic"]),
            "near": mean(by_fc["near"]),
        })
    n_nodeal = sum(s.U_R_star - s.V_R <= 0 for s in scenarios)
    counts = {f: sum(s.forecast == f for s in scenarios) for f in ("optimistic", "pessimistic", "near")}
    return rows, n_nodeal, counts


def format_table(rows, n, seed, n_nodeal, counts) -> str:
    head = (f"{'baseline':<15}{'mean':>7}{'median':>8}{'deal%':>7}{'early%':>8}{'stall%':>8}{'<0%':>7}"
            f"{'dealInst':>10}{'noDeal':>8}{'optim':>8}{'pessim':>8}{'near':>8}")
    lines = [f"seeds {seed}..{seed + n - 1} (n={n}); no-deal instances: {n_nodeal}; "
             f"brand forecast optimistic/pessimistic/near: "
             f"{counts['optimistic']}/{counts['pessimistic']}/{counts['near']}", head, "-" * len(head)]
    for r in rows:
        lines.append(f"{r['baseline']:<15}{r['mean']:>7.3f}{r['median']:>8.3f}"
                     f"{100 * r['deal_rate']:>6.1f}%{100 * r['early']:>7.1f}%{100 * r['stalled']:>7.1f}%"
                     f"{100 * r['share_neg']:>6.1f}%"
                     f"{r['mean_deal_inst']:>10.3f}{r['mean_nodeal_inst']:>8.3f}"
                     f"{r['opt']:>8.3f}{r['pess']:>8.3f}{r['near']:>8.3f}")
    lines.append("columns: mean/median score; deal% = episodes ending in a deal; early% = share of "
                 "those deals closed before message K; stall% = episodes with at least one "
                 "out-of-ballpark (stalled) proposal; <0% = share of "
                 "episodes scoring below 0; dealInst/noDeal = mean score on deal / no-deal "
                 "instances; optim/pessim/near = mean score by the brand's volume forecast.")
    return "\n".join(lines)


def run_shelf_baselines(n: int, seed: int, players=None):
    """Every scripted shelf player on shelf seeds seed..seed+n-1. Returns (rows, extras)."""
    from .shelf.baselines import SHELF_BASELINES
    from .shelf.env import ShelfEpisode
    from .shelf.scenario import generate as shelf_generate
    players = players or list(SHELF_BASELINES)
    scenarios = [shelf_generate(seed + i) for i in range(n)]
    rows = []
    for name in players:
        fn = SHELF_BASELINES[name]
        res = [fn(ShelfEpisode(s)).result() for s in scenarios]
        mean = lambda key: statistics.fmean(r[key] for r in res)
        rows.append({
            "player": name, "mean": mean("score"),
            "median": statistics.median(r["score"] for r in res),
            "share_neg": sum(r["score"] < 0 for r in res) / n,
            "deals": mean("slots_filled"), "messages": mean("messages_used"),
            "units_share": mean("units_share"), "gmv_share": mean("gmv_share"),
            "coverage": mean("coverage"), "errors": mean("errors"),
        })
    extras = {"slots_filled_by_oracle": statistics.fmean(s.plan.slots_filled for s in scenarios),
              "resampled": sum(s.draws > 1 for s in scenarios)}
    return rows, extras


def format_shelf_table(rows, n, seed, extras) -> str:
    head = (f"{'player':<31}{'mean':>7}{'median':>8}{'<0%':>7}{'deals':>7}{'msgs':>7}"
            f"{'units%':>8}{'gmv%':>7}{'cover':>7}{'errors':>8}")
    lines = [f"shelf seeds {seed}..{seed + n - 1} (n={n}); oracle mean slots filled "
             f"{extras['slots_filled_by_oracle']:.2f}; scenarios resampled: {extras['resampled']}",
             head, "-" * len(head)]
    for r in rows:
        lines.append(f"{r['player']:<31}{r['mean']:>7.3f}{r['median']:>8.3f}{100 * r['share_neg']:>6.1f}%"
                     f"{r['deals']:>7.2f}{r['messages']:>7.2f}{100 * r['units_share']:>7.1f}%"
                     f"{100 * r['gmv_share']:>6.1f}%{r['coverage']:>7.3f}{r['errors']:>8.2f}")
    lines.append("columns: mean/median score; <0% = share of seeds scoring below 0; deals = slots "
                 "filled by negotiated products; msgs = messages used (of M); units% / gmv% = shelf "
                 "units / GMV as a share of the most any feasible shelf sells; cover = demand-weighted "
                 "segment coverage; errors = invalid actions (free).")
    return "\n".join(lines)


def show_shelf(seed: int, out=print, agent: bool = False):
    from .shelf.env import ShelfEpisode, kickoff
    ep = ShelfEpisode(seed)
    s = ep.s
    if agent:
        out(ep.agent_brief())
        out("KICKOFF (first user message)")
        out(kickoff(ep))
        return ep
    out(ep.brief())
    out("HIDDEN NUMBERS")
    for pid in s.product_ids:
        p = s.product(pid)
        out(f"  {pid}: c=${p.c:.2f} Q_B={p.Q_B:,} ({p.forecast}) w_floor=${p.w_floor:.2f} "
            f"F_cap=${p.F_cap:,.0f} r_cap={p.r_cap:.3f} S=${p.S:,.0f} beta={p.beta:.2f} "
            f"g={p.holdback:.2f} rho={p.ballpark:.2f}")
        out("      allowance n=1..6: " + ", ".join(f"${p.allowance(n):,.0f}" for n in range(1, p.K + 1)))
    out("  interactions: " + ", ".join(f"{a}-{b} {m:+.0%}" for a, b, m in s.interactions))
    out("  segment weights: " + ", ".join(f"{n} {w:.2f}" for n, w in zip(s.segment_names, s.segment_weights)))
    pl = s.plan
    out(f"ORACLE PLAN: profit ${pl.profit:,.0f} vs all-filler ${s.baseline_profit:,.0f} "
        f"(gap ${pl.profit - s.baseline_profit:,.0f}); slots filled {pl.slots_filled} of {s.slots}")
    for pid in pl.assortment:
        out(f"  {pid}: {pl.messages[pid]} messages, {pl.units[pid]:,} units, profit ${pl.values[pid]:,.0f}")
    return ep


def show_styles(seed: int, styles_text, agent: bool = False, out=print) -> int:
    from .styles.env import StyledEpisode
    from .styles.scenario import StylesError, parse_styles
    try:
        styles = parse_styles(styles_text)
    except StylesError as e:
        print(str(e), file=sys.stderr)
        return 2
    ep = StyledEpisode(seed, styles)
    out(ep.agent_brief() if agent else ep.brief())
    s = ep.s
    out(f"HIDDEN: style {s.style}; parameters {json.dumps(s.style_params)}")
    out("  S = ${:,.0f}; allowance by engaged rounds n=1..{} under v4: ".format(s.S, s.K)
        + ", ".join(f"${s.allowance(n):,.0f}" for n in range(1, s.K + 1)))
    return 0


def play(seed: int, inp=input, out=print):
    ep = Episode(seed)
    out(ep.brief())
    while not ep.done:
        out(f"\n--- your message {ep.k + 1} of {ep.s.K} (one line, ending in a JSON action) ---")
        try:
            text = inp("> ")
        except EOFError:
            text = ""
        res = ep.step(text)
        out("\nBRAND: " + res.reply)
    s = ep.s
    out(f"\nSCORE: {ep.score():.3f}   (your gain over outside option: ${ep.gain():,.0f})")
    out("HIDDEN NUMBERS:")
    out(f"  unit cost c = ${s.c:.2f}; brand volume forecast Q_B = {s.Q_B:,} ({s.forecast})")
    out(f"  limits: wholesale floor ${s.w_floor:.2f}, fee cap ${s.F_cap:,.0f}, revenue share cap {s.r_cap:.3f}")
    out(f"  brand list profit A = ${s.A:,.0f}; walk-away V_B = ${s.V_B:,.0f}; beta = {s.beta:.2f}")
    out(f"  holdback g = {s.holdback:.3f} ({s.tone}); ballpark rho = {s.ballpark:.2f} "
        f"(asks with perceived concession above ${s.ballpark_limit:,.0f} stall)")
    out(f"  allowance by engaged rounds n=1..{s.K}: "
        + ", ".join(f"${s.allowance(n):,.0f}" for n in range(1, s.K + 1)))
    out(f"  engaged rounds this game: {ep.brand.n}")
    out(f"  best retailer profit the brand would accept U_R* = ${s.U_R_star:,.0f} "
        f"(outside option ${s.V_R:,.0f}; {'no-deal instance' if s.U_R_star <= s.V_R else 'deal instance'})")
    return ep


def main(argv=None):
    ap = argparse.ArgumentParser(prog="one_deal")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("baselines")
    b.add_argument("--n", type=int, default=2000)
    b.add_argument("--seed", type=int, default=0)
    pl = sub.add_parser("play")
    pl.add_argument("--seed", type=int, default=0)
    sh = sub.add_parser("show")
    sh.add_argument("--seed", type=int, default=0)
    sh.add_argument("--agent", action="store_true", help="print the tool-agent brief instead")
    r = sub.add_parser("run", help="play seeds with a model (or a scripted baseline) through the tools")
    r.add_argument("--env", choices=ENVS, default=DEFAULT_ENV, help="environment (default one-deal)")
    r.add_argument("--n", type=int, default=100)
    r.add_argument("--seed", type=int, default=0)
    r.add_argument("--out", required=True, help="run folder, e.g. runs/<name>")
    r.add_argument("--model", default=None, help=f"model name (or env {ENV_MODEL})")
    r.add_argument("--base-url", default=None, help=f"OpenAI-compatible base URL (or env {ENV_BASE_URL})")
    r.add_argument("--scripted", default=None, metavar="PLAYER",
                   help="play a scripted baseline through the tools instead of a model (no network): one-deal "
                        f"{', '.join(sorted(BASELINES))}; shelf: any shelf-baselines player")
    r.add_argument("--workers", type=int, default=4)
    r.add_argument("--deadline-minutes", type=float, default=120.0)
    r.add_argument("--timeout", type=float, default=120.0, help="seconds per HTTP request")
    r.add_argument("--temperature", type=float, default=None)
    r.add_argument("--max-tokens", type=int, default=None,
                   help=f"default {DEFAULT_MAX_TOKENS}; 8192 when the base URL host is api.deepseek.com")
    pb = r.add_mutually_exclusive_group()
    pb.add_argument("--pass-back", action="append", default=None, metavar="KEY",
                    help="assistant-message key sent back to the API on later requests (repeatable; "
                         f"default {', '.join(DEFAULT_PASSTHROUGH)})")
    pb.add_argument("--no-pass-back", action="store_true", help="send no extra assistant keys back")
    r.add_argument("--extra-body", default=None, help="JSON object merged into every request body")
    r.add_argument("--max-tool-calls", type=int, default=None,
                   help="tool calls per episode before it is abandoned (default: one-deal "
                        f"{DEFAULT_MAX_TOOL_CALLS['one-deal']}, shelf {DEFAULT_MAX_TOOL_CALLS['shelf']}, "
                        f"season {SEASON_MAX_TOOL_CALLS})")
    r.add_argument("--episode-timeout", type=float, default=None,
                   help="seconds of wall time per episode, checked before each model call (default none)")
    r.add_argument("--retry-errors", action="store_true", help="re-run seeds whose last record is an error")
    r.add_argument("--styles", default=None, metavar="A,B,C",
                   help="(--env styles) draw the brand's style only from these (default: all five); stored in "
                        "the run config, a resume with another value is refused")
    sb = sub.add_parser("shelf-baselines", help="scripted players on the shelf environment")
    sb.add_argument("--n", type=int, default=2000)
    sb.add_argument("--seed", type=int, default=0)
    ss = sub.add_parser("shelf-show", help="shelf brief, hidden numbers and oracle plan")
    ss.add_argument("--seed", type=int, default=0)
    ss.add_argument("--agent", action="store_true", help="print the tool-agent brief and kickoff instead")
    stb = sub.add_parser("styles-baselines", help="player x style table on the styles environment")
    stb.add_argument("--n", type=int, default=2000)
    stb.add_argument("--seed", type=int, default=0)
    stb.add_argument("--players", default=None, help="comma-separated players (default: all)")
    stb.add_argument("--workers", type=int, default=4)
    sts = sub.add_parser("styles-show", help="a styled scenario: brief and hidden style")
    sts.add_argument("--seed", type=int, default=0)
    sts.add_argument("--styles", default=None, metavar="A,B,C")
    sts.add_argument("--agent", action="store_true", help="print the tool-agent brief instead")
    sbs = sub.add_parser("season-baselines", help="scripted players on the season environment")
    sbs.add_argument("--n", type=int, default=500)
    sbs.add_argument("--seed", type=int, default=0)
    sbs.add_argument("--workers", type=int, default=1, help="processes (the reference planner takes ~1.5 s a seed)")
    sss = sub.add_parser("season-show", help="season public view, hidden truth and a scripted player's trace")
    sss.add_argument("--seed", type=int, default=0)
    sss.add_argument("--player", default="simple_haggler", help="scripted season player for the trace")
    sss.add_argument("--agent", action="store_true", help="print the tool-agent brief and kickoff instead")
    db = sub.add_parser("demand-baselines", help="scripted players + symbolic world model on demand")
    db.add_argument("--n", type=int, default=100)
    db.add_argument("--seed", type=int, default=10000)
    ds = sub.add_parser("demand-show", help="demand scenario public/hidden summary or agent brief")
    ds.add_argument("--seed", type=int, default=0)
    ds.add_argument("--agent", action="store_true")
    wb = sub.add_parser("warehouse-baselines", help="scripted players + symbolic world model on warehouse")
    wb.add_argument("--n", type=int, default=100)
    wb.add_argument("--seed", type=int, default=10000)
    ws = sub.add_parser("warehouse-show", help="warehouse scenario public/hidden summary or agent brief")
    ws.add_argument("--seed", type=int, default=0)
    ws.add_argument("--agent", action="store_true")
    ce = sub.add_parser("continual-eval", help="run continual learning benchmark (stationary or drifting)")
    ce.add_argument("--env", choices=("warehouse", "demand", "season"), default="warehouse")
    ce.add_argument("--mode", choices=("stationary", "drifting"), default="drifting")
    ce.add_argument("--n", type=int, default=20)
    ce.add_argument("--seed", type=int, default=20000)
    ce.add_argument("--shadow", type=int, default=0)
    ce.add_argument("--workers", type=int, default=4)
    se = sub.add_parser("suite-eval", help="run full QCom-Bench v2 suite evaluation")
    se.add_argument("--out", default=None, help="optional JSON output path")
    se.add_argument("--n-scale", type=float, default=1.0, help="scale seed counts (e.g. 0.2 for quick check)")
    se.add_argument("--seed", type=int, default=10000)
    se.add_argument("--workers", type=int, default=4)
    rp = sub.add_parser("report", help="summarise a run folder")
    rp.add_argument("run_dir")
    rp.add_argument("--env", choices=ENVS, default=None,
                    help="expected environment (default: read from the records); refuses on a mismatch")
    rp.add_argument("--pass-at", type=float, default=0.8)
    rp.add_argument("--no-baselines", action="store_true")
    rp.add_argument("--price-in-miss", type=float, default=None, help="$ per 1M input tokens, cache miss")
    rp.add_argument("--price-in-hit", type=float, default=None, help="$ per 1M input tokens, cache hit")
    rp.add_argument("--price-out", type=float, default=None, help="$ per 1M output (completion) tokens")
    a = ap.parse_args(argv)
    if a.cmd == "baselines":
        rows, n_nodeal, counts = run_baselines(a.n, a.seed)
        print(format_table(rows, a.n, a.seed, n_nodeal, counts))
    elif a.cmd == "play":
        play(a.seed)
    elif a.cmd == "shelf-baselines":
        rows, extras = run_shelf_baselines(a.n, a.seed)
        print(format_shelf_table(rows, a.n, a.seed, extras))
    elif a.cmd == "shelf-show":
        show_shelf(a.seed, agent=a.agent)
    elif a.cmd == "styles-baselines":
        from .styles.table import format_table as format_styles_table, style_table
        players = [x for x in a.players.split(",") if x] if a.players else None
        print(f"styles seeds {a.seed}..{a.seed + a.n - 1} (n={a.n})")
        print(format_styles_table(style_table(a.n, a.seed, players, workers=a.workers)))
    elif a.cmd == "styles-show":
        return show_styles(a.seed, a.styles, a.agent)
    elif a.cmd == "season-baselines":
        from .season.show import season_baselines_table
        print(season_baselines_table(a.n, a.seed, a.workers))
    elif a.cmd == "season-show" and a.agent:
        from .season.brief import kickoff as season_kickoff
        from .season.tools import SeasonToolEpisode
        ep = SeasonToolEpisode(a.seed)
        print(ep.agent_brief())
        print("KICKOFF")
        print(season_kickoff(ep))
    elif a.cmd == "season-show":
        from .season.registry import all_players
        from .season.show import show_season
        ALL_PLAYERS = all_players()
        if a.player not in ALL_PLAYERS:
            print(f"--player {a.player!r} is not a season player; use one of {', '.join(ALL_PLAYERS)}",
                  file=sys.stderr)
            return 2
        show_season(a.seed, a.player)
    elif a.cmd == "demand-baselines":
        from .demand.baselines import DEMAND_BASELINES
        from .demand.env import DemandEpisode
        from .demand.scenario import generate as dgen
        from .world_model.agents import world_model_demand
        scs = [dgen(a.seed + i) for i in range(a.n)]
        print(f"demand seeds {a.seed}..{a.seed + a.n - 1} (n={a.n})")
        for name, fn in list(DEMAND_BASELINES.items()) + [("symbolic_world_model", world_model_demand)]:
            vals = [fn(DemandEpisode(sc)).result()["score"] for sc in scs]
            print(f"  {name:28s} mean={statistics.fmean(vals):+.4f}  med={statistics.median(vals):+.4f}")
    elif a.cmd == "demand-show":
        from .demand.tools import DemandToolEpisode, kickoff as dkick
        ep = DemandToolEpisode(a.seed)
        if a.agent:
            print(ep.agent_brief())
            print("KICKOFF\n" + dkick(ep))
        else:
            print(json.dumps(ep.public(), indent=2)[:2500])
    elif a.cmd == "warehouse-baselines":
        from .warehouse.baselines import WAREHOUSE_BASELINES
        from .warehouse.env import WarehouseEpisode
        from .warehouse.scenario import generate as wgen
        from .world_model.agents import world_model_warehouse
        scs = [wgen(a.seed + i) for i in range(a.n)]
        print(f"warehouse seeds {a.seed}..{a.seed + a.n - 1} (n={a.n})")
        for name, fn in list(WAREHOUSE_BASELINES.items()) + [("symbolic_world_model", world_model_warehouse)]:
            vals = [fn(WarehouseEpisode(sc)).result()["score"] for sc in scs]
            print(f"  {name:28s} mean={statistics.fmean(vals):+.4f}  med={statistics.median(vals):+.4f}")
    elif a.cmd == "warehouse-show":
        from .warehouse.tools import WarehouseToolEpisode, kickoff as wkick
        ep = WarehouseToolEpisode(a.seed)
        if a.agent:
            print(ep.agent_brief())
            print("KICKOFF\n" + wkick(ep))
        else:
            print(json.dumps(ep.public(), indent=2)[:2500])
    elif a.cmd == "continual-eval":
        from .continual.harness import run_continual_benchmark
        res = run_continual_benchmark(a.env, list(range(a.seed, a.seed + a.n)), mode=a.mode,
                                      shadow_episodes=a.shadow, workers=a.workers)
        print(json.dumps(res, indent=2))
    elif a.cmd == "suite-eval":
        from .suite import run_suite_eval
        k = max(0.05, float(a.n_scale))
        res = run_suite_eval(
            n_one_deal=max(10, int(round(200 * k))),
            n_styles=max(10, int(round(200 * k))),
            n_shelf=max(10, int(round(200 * k))),
            n_season=max(5, int(round(100 * k))),
            n_demand=max(10, int(round(150 * k))),
            n_warehouse=max(10, int(round(150 * k))),
            n_continual=max(4, int(round(40 * k))),
            seed_start=a.seed,
            workers=a.workers,
            out_path=a.out,
        )
        print(json.dumps(res["composite"], indent=2))
    elif a.cmd == "run":
        return cmd_run(a)
    elif a.cmd == "report":
        if a.env is not None:
            got = sorted({record_env(r) for r in load_records(a.run_dir)})
            if got and got != [a.env]:
                print(f"{a.run_dir} holds {', '.join(got)} episodes, not {a.env}", file=sys.stderr)
                return 2
        print(report(a.run_dir, pass_at=a.pass_at, with_baselines=not a.no_baselines,
                     price_in_miss=a.price_in_miss, price_in_hit=a.price_in_hit, price_out=a.price_out))
    else:
        ep = Episode(a.seed)
        print(ep.agent_brief() if a.agent else ep.brief())
    return 0


def cmd_run(a) -> int:
    seeds = list(range(a.seed, a.seed + a.n))
    env = a.env
    styles = None
    if a.styles is not None:
        from .styles.scenario import StylesError, parse_styles
        if env != "styles":
            print("--styles needs --env styles", file=sys.stderr)
            return 2
        try:
            styles = parse_styles(a.styles)
        except StylesError as e:
            print(str(e), file=sys.stderr)
            return 2
    if a.scripted:
        if env == "shelf":
            from .shelf.baselines import SHELF_BASELINES
            known = SHELF_BASELINES
        elif env == "styles":
            from .styles.baselines import STYLE_PLAYERS
            known = STYLE_PLAYERS
        elif env == "season":
            from .season.registry import all_players as season_players
            known = season_players()
        else:
            known = BASELINES
        if a.scripted not in known:
            print(f"--scripted {a.scripted!r} is not a {env} player; use one of {', '.join(sorted(known))}",
                  file=sys.stderr)
            return 2
        name = f"scripted:{a.scripted}"
        client = lambda sd: ScriptedChatClient(a.scripted, sd, env=env, styles=styles)  # per-episode state
        cfg = {"model": name, "scripted": a.scripted, "base_url": None}
        secret = None
    else:
        base_url = a.base_url or os.environ.get(ENV_BASE_URL)
        name = a.model or os.environ.get(ENV_MODEL)
        secret = os.environ.get(ENV_API_KEY) or None  # environment only; never a flag
        extra = None
        if a.extra_body:
            try:
                extra = json.loads(a.extra_body)
            except json.JSONDecodeError as e:
                print(f"--extra-body is not valid JSON: {e}", file=sys.stderr)
                return 2
            if not isinstance(extra, dict):
                print("--extra-body must be a JSON object", file=sys.stderr)
                return 2
        max_tokens = a.max_tokens if a.max_tokens is not None else default_max_tokens(base_url)
        pass_back = [] if a.no_pass_back else list(a.pass_back or DEFAULT_PASSTHROUGH)
        try:
            client = HttpChatClient(base_url, name, secret, timeout=a.timeout, temperature=a.temperature,
                                    max_tokens=max_tokens, extra_body=extra, passthrough_keys=pass_back)
        except ValueError as e:
            print(str(e), file=sys.stderr)
            return 2
        print(f"max_tokens: {max_tokens} ({'flag' if a.max_tokens is not None else 'default for this host'})   "
              f"pass back on assistant turns: {', '.join(pass_back) or 'none'}")
        cfg = {"model": name, "scripted": None, "base_url": base_url, "timeout": a.timeout,
               "temperature": a.temperature, "max_tokens": max_tokens,
               "max_tokens_source": "flag" if a.max_tokens is not None else "default",
               "extra_body": extra, "pass_back": pass_back, "api_key_set": secret is not None}
    try:
        res = run_many(client, seeds, a.out, workers=a.workers, deadline_minutes=a.deadline_minutes,
                       model_name=name, config=cfg, retry_errors=a.retry_errors,
                       max_tool_calls=a.max_tool_calls, secret=secret, env=env,
                       episode_timeout=a.episode_timeout, styles=styles)
    except EnvMismatch as e:
        print(str(e), file=sys.stderr)
        return 2
    return 0 if res["errors"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
