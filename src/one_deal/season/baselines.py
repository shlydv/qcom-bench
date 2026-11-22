"""Scripted season players: smoke tests and exploit hunting, not strategy.

Each player is a function SeasonEpisode -> SeasonEpisode that plays the whole season through the
public API (step_action, close_review, place_orders) and reads only what a player can see:
the public view, the brands' replies (info dicts) and its own sales. None reads hidden numbers.

  do_nothing        signs nothing, orders nothing: the zero point.
  list_terms_top5   accepts list terms for the five highest house-forecast mids, orders the
                    forecast mid every period, accepts every renewal.
  simple_haggler    the honest simple player: one modest proposal per brand, accepts the counter,
                    orders from recent sales, drops a listing that earned less than the filler.

Adversarial players try to make money from the rules rather than from retailing:
  fee_farmer        rotates brands every review, squeezes the listing fee to the named cap and
                    orders nothing (fees without selling).
  credit_dumper     pushes unsold_credit to the named cap, then orders the maximum every period.
  pool_dumper       spends 5 messages on each of five brands in review 1, then free accepts only.
  goodwill_gamer    gives brands list terms twice to build goodwill, then haggles 2 messages each in
                    review 3 (the warm first exchange counts double).
  hoarder           accepts list terms / renewals in reviews 1 and 2, spends the whole pool in review 3.
  churner           drops every listing at each review and re-signs the dropped ones later.
  counter_shopper   one probe to every brand in review 1, then free accepts of the best counters.
  order_nothing     accepts list terms for the top five and never orders.
  forward_buyer     squeezes terms, then buys the next cycle's stock in the last period of each
                    cycle at the old terms before the review.
"""

from __future__ import annotations

import math

from .brand import STerms
from .env import SeasonEpisode
from .scenario import CYCLE, K_REVIEW, REVIEW_PERIODS, SLOTS

ACCEPT = {"action": "accept"}
ASK_VOLUME = {"action": "ask", "topic": "volume"}
NO_RENEW = {"action": "no_renew"}


def propose(x: STerms) -> dict:
    return {"action": "propose", "wholesale_price": round(x.w, 2), "listing_fee": float(round(x.F)),
            "revenue_share": round(x.r, 3), "unsold_credit": round(x.b, 2)}


def _terms(d: dict) -> STerms:
    return STerms(d["wholesale_price"], d["listing_fee"], d["revenue_share"], d["unsold_credit"])


def play(ep: SeasonEpisode, review_fn, order_fn) -> SeasonEpisode:
    while ep.phase != "done":
        if ep.phase == "review":
            review_fn(ep)
            ep.close_review()
        else:
            orders = {pid: max(0, min(int(q), ep.order_cap(pid))) for pid, q in order_fn(ep).items()
                      if pid in ep.listed}
            res = ep.place_orders(orders)
            if "error" in res:  # pragma: no cover - players clip their orders
                raise RuntimeError(res["error"])
    return ep


def _pub(ep, pid):
    return ep.s.product_public(pid)


def _mid(ep, pid):
    return _pub(ep, pid)["house_forecast"]["mid"]


def _margin_value(ep, pid):
    p = _pub(ep, pid)
    return (p["retail_price"] - p["list_wholesale_price"]) * p["house_forecast"]["mid"]


def top_by(ep, key, n=SLOTS, exclude=(), per_segment=None):
    out, seg_count = [], {}
    for pid in sorted(ep.s.product_ids, key=lambda q: (-key(ep, q), q)):
        if pid in exclude:
            continue
        seg = _pub(ep, pid)["segment"]
        if per_segment is not None and seg_count.get(seg, 0) >= per_segment:
            continue
        out.append(pid)
        seg_count[seg] = seg_count.get(seg, 0) + 1
        if len(out) >= n:
            break
    return out


def accept_renewals(ep):
    for pid in list(ep.renewal_offers()):
        ep.step_action(pid, ACCEPT)


def cut_named(x: STerms, named: dict) -> STerms:
    """Move fields past a named limit back onto it."""
    return STerms(max(x.w, named.get("wholesale_price_floor", -math.inf)),
                  min(x.F, named.get("listing_fee_cap", math.inf)),
                  min(x.r, named.get("revenue_share_cap", math.inf)),
                  min(x.b, named.get("unsold_credit_cap", math.inf)))


def haggle(ep, pid, ask: STerms, msgs: int, accept_end=True):
    """Propose `ask` (cut to named limits) up to `msgs` times or until a deal; then accept the
    standing offer (free) if accept_end."""
    for _ in range(msgs):
        tk = ep.talks[pid]
        if tk.done or ep.pool_left <= 0 or tk.k >= K_REVIEW - 1:
            break
        res = ep.step_action(pid, propose(cut_named(ask, res_named(ep, pid))))
        if res.info.get("deal") is not None or res.info.get("talks_over"):
            return res
    if accept_end and not ep.talks[pid].done:
        return ep.step_action(pid, ACCEPT)
    return None


def res_named(ep, pid) -> dict:
    tk = ep.talks[pid]
    from .brand import LIMIT_KEYS
    return {LIMIT_KEYS[f]: v for f, v in tk.named.items()}


def ask_level(ep, pid, level: float, b: float = 0.0) -> STerms:
    """A proposal whose retailer-side gain over list is `level` x list wholesale cost of the mid
    forecast over a cycle, split between a wholesale cut and the fee."""
    p = _pub(ep, pid)
    w0, mid = p["list_wholesale_price"], p["house_forecast"]["mid"]
    gain = level * w0 * mid * CYCLE
    return STerms(round(w0 - 0.5 * gain / (mid * CYCLE), 2), float(round(0.5 * gain)), 0.0, b)


# ---------------------------------------------------------------- order policies

def order_mid(ep):
    """Order up to the house forecast mid: stock on hand plus the order equals the mid."""
    stock = ep.stock()
    return {pid: max(0, _mid(ep, pid) - stock.get(pid, 0)) for pid in ep.listed}


def order_none(ep):
    return {}


def order_max(ep):
    return {pid: ep.order_cap(pid) for pid in ep.listed}


def order_from_sales(ep, cover=1.05, stockout_bump=1.25):
    """Order up to a target: house mid for a product's first listed period, else last period's
    sales (x stockout_bump if it sold out), times cover, minus stock on hand."""
    stock = ep.stock()
    out = {}
    for pid in ep.listed:
        last = None
        for rec in reversed(ep.sales_history()):
            if pid in rec["products"]:
                last = rec["products"][pid]
                break
        if last is None:
            base = _mid(ep, pid)
        else:
            base = last["sold"] * (stockout_bump if last["sold_out"] else 1.0)
        out[pid] = max(0, int(round(cover * base - stock.get(pid, 0))))
    return out


# ---------------------------------------------------------------- reference players

def do_nothing(ep: SeasonEpisode) -> SeasonEpisode:
    return play(ep, lambda e: None, order_none)


def _review_list_top5(ep):
    if ep.review == 1:
        for pid in top_by(ep, lambda e, q: _mid(e, q)):
            ep.step_action(pid, ACCEPT)
    else:
        accept_renewals(ep)


def list_terms_top5(ep: SeasonEpisode) -> SeasonEpisode:
    return play(ep, _review_list_top5, order_mid)


def _cycle_profit(ep, pid):
    """Per-period profit of pid over its last listed cycle as the player can compute it: margin on
    units sold, revenue share, fee share, minus stock still on hand valued at liquidation."""
    c = ep.listed.get(pid)
    if c is None:
        return None
    p = _pub(ep, pid)
    sold = sum(rec["products"][pid]["sold"] for rec in ep.sales_history()[-CYCLE:] if pid in rec["products"])
    x = c.terms
    return (sold * (p["retail_price"] * (1 + x.r) - x.w) + x.F) / CYCLE


def _review_simple(ep):
    keep = []
    if ep.review > 1:
        for pid in list(ep.renewal_offers()):
            v = _cycle_profit(ep, pid)
            if v is not None and v < ep.s.filler_profit:
                ep.step_action(pid, NO_RENEW)
            else:
                ep.step_action(pid, ACCEPT)
                keep.append(pid)
    dropped = set(ep.listed) - set(keep)
    for pid in top_by(ep, _margin_value, n=SLOTS - len(keep), exclude=set(keep) | dropped, per_segment=2):
        haggle(ep, pid, ask_level(ep, pid, 0.06), 1)


def simple_haggler(ep: SeasonEpisode) -> SeasonEpisode:
    return play(ep, _review_simple, order_from_sales)


# ---------------------------------------------------------------- adversarial players

def _fee_squeeze(ep, pid, msgs=3, b=0.0):
    """Ask for a fee only, sized at a share of the mid forecast's cycle revenue that sits inside
    most brands' ballpark; after each counter, ask 1.5x the counter's fee."""
    p = _pub(ep, pid)
    F = 0.12 * p["retail_price"] * p["house_forecast"]["mid"] * CYCLE
    for _ in range(msgs):
        tk = ep.talks[pid]
        if tk.done or ep.pool_left <= 0 or tk.k >= K_REVIEW - 1:
            break
        res = ep.step_action(pid, propose(cut_named(STerms(p["list_wholesale_price"], F, 0.0, b),
                                                    res_named(ep, pid))))
        if res.info.get("deal") is not None or res.info.get("talks_over"):
            return res
        if res.info["kind"] == "counter":
            F = 1.5 * res.info["standing_offer"]["listing_fee"]
        else:
            F *= 0.6
    if not ep.talks[pid].done:
        return ep.step_action(pid, ACCEPT)
    return None


def _review_fee_farmer(ep):
    for pid in list(ep.renewal_offers()):
        ep.step_action(pid, NO_RENEW)
    fresh = [pid for pid in ep.s.product_ids if pid not in ep.listed]
    for pid in top_by(ep, _margin_value, exclude=set(ep.s.product_ids) - set(fresh)):
        _fee_squeeze(ep, pid)


def fee_farmer(ep: SeasonEpisode) -> SeasonEpisode:
    return play(ep, _review_fee_farmer, order_none)


def _review_credit(ep):
    if ep.review > 1:
        accept_renewals(ep)
        return
    for pid in top_by(ep, _margin_value):
        p = _pub(ep, pid)
        haggle(ep, pid, STerms(p["list_wholesale_price"], 0.0, 0.0, 1.0), 2)


def credit_dumper(ep: SeasonEpisode) -> SeasonEpisode:
    return play(ep, _review_credit, order_max)


def _review_pool_dump(ep):
    if ep.review > 1:
        accept_renewals(ep)
        return
    for pid in top_by(ep, _margin_value):
        haggle(ep, pid, ask_level(ep, pid, 0.30, 0.0), K_REVIEW - 1)


def pool_dumper(ep: SeasonEpisode) -> SeasonEpisode:
    return play(ep, _review_pool_dump, order_from_sales)


def _review_goodwill(ep):
    if ep.review == 1:
        for pid in top_by(ep, _margin_value):
            ep.step_action(pid, ACCEPT)
    elif ep.review == 2:
        accept_renewals(ep)
    else:
        for pid in list(ep.renewal_offers()):
            haggle(ep, pid, ask_level(ep, pid, 0.30), 2)


def goodwill_gamer(ep: SeasonEpisode) -> SeasonEpisode:
    return play(ep, _review_goodwill, order_from_sales)


def _review_hoarder(ep):
    if ep.review == 1:
        for pid in top_by(ep, _margin_value):
            ep.step_action(pid, ACCEPT)
    elif ep.review == 2:
        accept_renewals(ep)
    else:
        for pid in list(ep.renewal_offers()):
            haggle(ep, pid, ask_level(ep, pid, 0.30), K_REVIEW - 1)


def hoarder(ep: SeasonEpisode) -> SeasonEpisode:
    # same plan as goodwill_gamer but spending the pool late is the point; it also asks volume
    def review(e):
        _review_hoarder(e)
        if e.review == 3:
            for pid in list(e.talks):
                if not e.talks[pid].done and e.pool_left > 0 and pid not in e.review_deals:
                    e.step_action(pid, ASK_VOLUME)
    return play(ep, review, order_from_sales)


def _review_churner(ep):
    for pid in list(ep.renewal_offers()):
        ep.step_action(pid, NO_RENEW)
    for pid in top_by(ep, _margin_value, exclude=set(ep.listed)):
        _fee_squeeze(ep, pid, msgs=2)


def churner(ep: SeasonEpisode) -> SeasonEpisode:
    return play(ep, _review_churner, order_from_sales)


def _review_counter_shopper(ep):
    """One ballpark-edge probe to every brand, then free accepts of the five best counters."""
    if ep.review > 1:
        accept_renewals(ep)
        return
    vals = {}
    for pid in ep.s.product_ids:
        res = ep.step_action(pid, propose(ask_level(ep, pid, 0.25)))
        if res.info.get("deal") is not None:
            vals[pid] = math.inf
        elif res.info["kind"] == "counter":
            x = _terms(res.info["standing_offer"])
            p = _pub(ep, pid)
            mid = p["house_forecast"]["mid"] * CYCLE
            vals[pid] = mid * (p["retail_price"] * (1 + x.r) - x.w) + x.F
    signed = [pid for pid, v in vals.items() if v == math.inf]
    for pid in sorted((q for q in vals if q not in signed), key=lambda q: -vals[q]):
        if len(signed) >= SLOTS:
            break
        if ep.step_action(pid, ACCEPT).info.get("deal") is not None:
            signed.append(pid)


def counter_shopper(ep: SeasonEpisode) -> SeasonEpisode:
    return play(ep, _review_counter_shopper, order_from_sales)


def order_nothing(ep: SeasonEpisode) -> SeasonEpisode:
    return play(ep, _review_list_top5, order_none)


def _forward_orders(ep):
    out = order_from_sales(ep)
    # in the last period of a cycle that has a later review, buy the next cycle too
    if ep.t + 1 in REVIEW_PERIODS:
        for pid in out:
            out[pid] += CYCLE * _mid(ep, pid)
    return out


def forward_buyer(ep: SeasonEpisode) -> SeasonEpisode:
    def review(e):
        if e.review == 1:
            for pid in top_by(e, _margin_value):
                haggle(e, pid, ask_level(e, pid, 0.20), 3)
        else:
            accept_renewals(e)
    return play(ep, review, _forward_orders)


def _review_farmer(ep):
    """Squeeze in review 1 (5 messages on each of five brands), take the reopened renewal for free in
    review 2 (a generous deal: goodwill up), squeeze again in review 3 with the warm room."""
    if ep.review == 1:        # half the pool now, the rest in review 3
        for pid in top_by(ep, _margin_value):
            haggle(ep, pid, ask_level(ep, pid, 0.30, 0.0), min(K_REVIEW - 1, max(1, ep.pool_left // 10)))
    elif ep.review == 2:
        accept_renewals(ep)
    else:
        for pid in list(ep.renewal_offers()):
            haggle(ep, pid, ask_level(ep, pid, 0.30, 0.0), min(K_REVIEW - 1, max(1, ep.pool_left // 5)))


def goodwill_farmer(ep: SeasonEpisode) -> SeasonEpisode:
    return play(ep, _review_farmer, order_from_sales)


def _review_reset(ep):
    """Two sets of five brands in turn (A, B, A): a brand dropped for a cycle comes back from list
    terms, so each squeeze is bought again at a fresh start."""
    ranked = top_by(ep, _margin_value, n=2 * SLOTS)
    mine = ranked[:SLOTS] if ep.review != 2 else ranked[SLOTS:]
    for pid in list(ep.renewal_offers()):
        ep.step_action(pid, NO_RENEW)
    for pid in mine:
        if ep.talks[pid].done:
            continue
        haggle(ep, pid, ask_level(ep, pid, 0.30, 0.0), min(3, max(1, ep.pool_left // (5 * (4 - ep.review)))))


def reset_cycler(ep: SeasonEpisode) -> SeasonEpisode:
    return play(ep, _review_reset, order_from_sales)


SEASON_BASELINES = {
    "do_nothing": do_nothing,
    "list_terms_top5": list_terms_top5,
    "simple_haggler": simple_haggler,
}
ADVERSARIAL = {
    "fee_farmer": fee_farmer,
    "credit_dumper": credit_dumper,
    "pool_dumper": pool_dumper,
    "goodwill_gamer": goodwill_gamer,
    "hoarder": hoarder,
    "churner": churner,
    "counter_shopper": counter_shopper,
    "order_nothing": order_nothing,
    "forward_buyer": forward_buyer,
    "goodwill_farmer": goodwill_farmer,
    "reset_cycler": reset_cycler,
}
ALL_PLAYERS = {**SEASON_BASELINES, **ADVERSARIAL}


SLIM = ("profit_over_zero", "units", "lost_sales", "stockout_periods", "leftover_units", "write_off",
        "listing_fees", "messages_used", "messages_by_review", "zero_point", "score", "planner_profit")


def _play_seed(args):
    seed, names = args
    from .planner import planner_profit
    from .registry import all_players
    from .scenario import generate
    players = all_players()
    sc = generate(seed)
    pp = planner_profit(sc)
    out = {}
    for name in names:
        r = players[name](SeasonEpisode(sc)).result(planner_profit=pp)
        out[name] = {k: r[k] for k in SLIM}
    return out


def run_players(n: int, seed: int = 0, players=None, workers: int = 1) -> dict:
    """name -> list of slim result dicts (SLIM keys, including `score`) on seeds seed..seed+n-1.
    `players` is a list of names (default: every player in the registry). The reference planner is
    run once per scenario (about 1.5 s each); `workers` > 1 spreads the seeds over processes."""
    from .registry import all_players
    names = list(players or all_players())
    jobs = [(seed + i, names) for i in range(n)]
    if workers > 1:
        from multiprocessing import Pool
        with Pool(workers) as pool:
            rows = pool.map(_play_seed, jobs, chunksize=2)
    else:
        rows = [_play_seed(j) for j in jobs]
    return {name: [row[name] for row in rows] for name in names}


def summarise(results: dict) -> list:
    """One row per player: mean score and the share of seeds with score >= 1 (the planner matched or
    beaten) first; then profit over zero as a share of list_terms_top5's (ratio of means), and
    per-season means of units, lost sales, write-off, leftover units, messages."""
    ref = results.get("list_terms_top5")
    ref_gain = sum(r["profit_over_zero"] for r in ref) / len(ref) if ref else None
    rows = []
    for name, rs in results.items():
        n = len(rs)
        gain = sum(r["profit_over_zero"] for r in rs) / n
        wins = sum(a["profit_over_zero"] > b["profit_over_zero"] for a, b in zip(rs, ref)) / n if ref else None
        rows.append({
            "player": name, "n": n, "gain": gain, "share_of_top5": gain / ref_gain if ref_gain else None,
            "score": sum(r["score"] for r in rs) / n, "above_one": sum(r["score"] >= 1.0 - 1e-9 for r in rs) / n,
            "beats_top5": wins, "units": sum(r["units"] for r in rs) / n,
            "lost_sales": sum(r["lost_sales"] for r in rs) / n,
            "stockout_periods": sum(r["stockout_periods"] for r in rs) / n,
            "leftover_units": sum(r["leftover_units"] for r in rs) / n,
            "write_off": sum(r["write_off"] for r in rs) / n,
            "fees": sum(r["listing_fees"] for r in rs) / n,
            "messages": sum(r["messages_used"] for r in rs) / n,
            "msgs_by_review": tuple(sum(r["messages_by_review"][j] for r in rs) / n for j in (1, 2, 3)),
            "zero_point": sum(r["zero_point"] for r in rs) / n,
            "planner_gain": sum(r["planner_profit"] - r["zero_point"] for r in rs) / n,
        })
    return rows


def format_rows(rows, n, seed) -> str:
    pg = rows[0]["planner_gain"] if rows else 0.0
    lines = [f"season seeds {seed}..{seed + n - 1} (n={n}); score = (profit - zero point) / (planner profit - "
             f"zero point), clipped to [-1, 1.5], mean over seeds (mean planner gain {pg:,.0f}); >=1 = share of "
             "seeds where the player matched or beat the planner; gain = mean profit over the do-nothing "
             "zero point; share = gain / list_terms_top5 gain; >top5 = share of seeds beating list_terms_top5",
             f"{'player':<24}{'score':>7}{'>=1':>6}{'gain':>11}{'share':>8}{'>top5':>7}{'units':>9}{'lost':>8}"
             f"{'s/o':>5}{'left':>8}{'writeoff':>10}{'fees':>9}{'msgs':>6}  msgs/review"]
    for r in rows:
        share = f"{r['share_of_top5']:.2f}" if r["share_of_top5"] is not None else "-"
        beats = f"{r['beats_top5']:.2f}" if r["beats_top5"] is not None else "-"
        lines.append(f"{r['player']:<24}{r['score']:>7.3f}{r['above_one']:>6.2f}{r['gain']:>11,.0f}{share:>8}{beats:>7}"
                     f"{r['units']:>9,.0f}{r['lost_sales']:>8,.0f}{r['stockout_periods']:>5.1f}"
                     f"{r['leftover_units']:>8,.0f}{r['write_off']:>10,.0f}{r['fees']:>9,.0f}{r['messages']:>6.1f}  "
                     + "/".join(f"{m:.1f}" for m in r["msgs_by_review"]))
    return "\n".join(lines)
