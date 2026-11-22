"""Player x style table: mean score of scripted players on the styled scenarios of seeds 0..n-1."""

from __future__ import annotations

import statistics
from concurrent.futures import ProcessPoolExecutor
from typing import Optional, Sequence

from .scenario import STYLES, generate_styled


def _cell(args):
    name, style, seeds = args
    from .baselines import STYLE_PLAYERS
    from .env import StyledEpisode
    fn = STYLE_PLAYERS[name]
    deal_inst, all_inst, deals = [], [], 0
    for sd in seeds:
        s = generate_styled(sd, [style])
        ep = fn(StyledEpisode(s))
        if not ep.done:  # a player that stops early (v4's oracle fallback, style-specific) walks away
            ep.step_action({"action": "walk_away"})
        sc = ep.score()
        all_inst.append(sc)
        if s.U_R_star - s.V_R > 0:
            deal_inst.append(sc)
        deals += ep.deal is not None
    return name, style, deal_inst, all_inst, deals


def style_table(n: int = 2000, seed: int = 0, players: Optional[Sequence[str]] = None,
                workers: int = 4) -> dict:
    """{player: {style: {"all": mean, "deal": mean, "n": n, "n_deal": m, "deal_rate": r}}}. Every
    style cell uses the SAME seeds, each seed's base scenario drawn with that style forced (so the
    cells differ only by the brand's style)."""
    from .baselines import STYLE_PLAYERS
    players = list(players or STYLE_PLAYERS)
    seeds = list(range(seed, seed + n))
    jobs = [(p, st, seeds) for p in players for st in STYLES]
    out: dict = {p: {} for p in players}
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for name, st, di, al, deals in ex.map(_cell, jobs):
            out[name][st] = {"all": statistics.fmean(al), "deal": statistics.fmean(di) if di else float("nan"),
                             "n": len(al), "n_deal": len(di), "deal_rate": deals / len(al),
                             "scores": al}
    return out


def mix(cells: dict, key: str) -> float:
    """Mean over the five styles with equal weight (the uniform default mix)."""
    return statistics.fmean(c[key] for c in cells.values())


def format_table(res: dict) -> str:
    head = f"{'player':<16}" + "".join(f"{st:>13}" for st in STYLES) + f"{'mix':>9}"
    lines = []
    for key, title in (("deal", "mean score on deal instances"), ("all", "mean score on all instances")):
        lines += [title, head, "-" * len(head)]
        for p, cells in res.items():
            lines.append(f"{p:<16}" + "".join(f"{cells[st][key]:>13.3f}" for st in STYLES)
                         + f"{mix(cells, key):>9.3f}")
        lines.append("")
    return "\n".join(lines)
