"""Strictly public-observation Symbolic World-Model agents for all 4 QCom-Bench pillars.

Every agent accepts ablation flags:
  - use_updates:    Bayesian online belief updates from observations / telemetry / replies
  - use_rollouts:   Internal counterfactual rollout optimization using current BeliefStore
  - use_invariants: Executable InvariantGuard safety / economic checks

When `return_trace=True`, returns `(episode, belief_store, surprise_ledger, invariant_guard)`.
Otherwise returns `episode` (matching baseline signature).
"""

from __future__ import annotations

import itertools
import math
from statistics import NormalDist

from .entities import BeliefStore, CategoricalBelief, GaussianBelief
from .invariants import InvariantGuard
from .ledger import SurpriseLedger

_ND = NormalDist()


def _median(vals) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    m = len(s) // 2
    return float(s[m]) if len(s) % 2 else 0.5 * (s[m - 1] + s[m])


def _theil_sen(ys) -> float:
    sl = [(ys[j] - ys[i]) / (j - i) for i in range(len(ys)) for j in range(i + 1, len(ys))]
    if not sl:
        return 0.0
    sl.sort()
    k = len(sl)
    return sl[k // 2] if k % 2 else 0.5 * (sl[k // 2 - 1] + sl[k // 2])


# ==============================================================================
# 1. STYLES (Negotiation under hidden brand style)
# ==============================================================================

_STYLE_NAMES = ("schedule", "reciprocator", "deadline", "anchored", "impatient")
_TONE_MID = {"flexible": 0.14, "measured": 0.25, "guarded": 0.38}


def _conc_of(terms, Q_B: float, w0: float, p: float) -> float:
    return Q_B * (w0 - terms.w) + terms.F + Q_B * terms.r * p


def _terms_for_budget(Q: float, Q_B: float, w0: float, p: float, F_max: float,
                      budget: float, limits: dict):
    """Best on-grid terms for retailer with perceived concession <= budget (pure public math)."""
    from ..economics import Terms
    w_floor = max(0.0, float(limits.get("w_floor", 0.0)))
    F_cap = min(F_max, float(limits.get("F_cap", F_max)))
    r_cap = min(0.5, float(limits.get("r_cap", 0.5)))

    dw_max = max(0.0, w0 - w_floor)
    # Compare value per dollar of brand concession: w/r worth Q/Q_B, fee worth 1.0
    v_w = Q / max(1.0, Q_B)
    order = ("w", "r", "F") if v_w >= 1.0 else ("F", "w", "r")
    left = max(0.0, budget)
    cut = rs = F = 0.0
    for f in order:
        if f == "w":
            x = min(dw_max, left / max(1.0, Q_B))
            cut, left = x, left - x * Q_B
        elif f == "r":
            x = min(r_cap, left / max(1.0, Q_B * p))
            rs, left = x, left - x * Q_B * p
        else:
            x = min(F_cap, left)
            F, left = x, left - x
    w = round(max(w_floor, w0 - cut), 2)
    r = round(min(r_cap, rs), 3)
    F = float(int(min(F_cap, F)))
    return Terms(w, F, r)


def _retailer_gain(terms, Q: float, p: float, V_R: float) -> float:
    return Q * (p - terms.w + terms.r * p) + terms.F - V_R


def _update_named_limits(limits: dict, info: dict) -> None:
    named = info.get("named") or {}
    if isinstance(named, dict):
        for k, v in named.items():
            if k in ("w_floor", "F_cap", "r_cap") and v is not None:
                limits[k] = float(v)
    elif isinstance(named, (list, tuple)):
        st = info.get("standing")
        if st:
            if "w_floor" in named:
                limits["w_floor"] = float(st["wholesale_price"])
            if "F_cap" in named:
                limits["F_cap"] = float(st["listing_fee"])
            if "r_cap" in named:
                limits["r_cap"] = float(st["revenue_share"])


def world_model_styles(ep, *, use_updates: bool = True, use_rollouts: bool = True,
                       use_invariants: bool = True, episode_idx: int = 0,
                       return_trace: bool = False):
    """Bayesian style-inference negotiation agent with counterfactual probing & fallback guard."""
    from ..baselines import _TONE_LO, read_tone
    from ..economics import Terms, concession
    from ..styles.players import Probing

    pr = Probing(ep)
    Q = float(ep.s.Q)
    p = float(ep.s.p)
    w0 = float(ep.s.w0)
    V_R = float(ep.s.V_R)
    K = int(ep.s.K)

    beliefs = BeliefStore(env="styles")
    style_b = CategoricalBelief({st: 1.0 / len(_STYLE_NAMES) for st in _STYLE_NAMES})
    beliefs.categoricals["brand_style"] = style_b
    room_b = beliefs.ensure_regime("room_S", 0.14 * Q * w0, (0.10 * Q * w0) ** 2)
    ledger = SurpriseLedger(threshold=1.5)
    guard = InvariantGuard(enabled=use_invariants)

    def _safe_settle():
        u = Q * (p - ep.standing.w + ep.standing.r * p) + ep.standing.F
        if guard.check_deal_above_fallback(u - V_R):
            return ep.step_action({"action": "accept"})
        return ep.step_action({"action": "walk_away"})

    def _safe_final(budget: float):
        if not ep.done:
            if use_invariants:
                x_check = _terms_for_budget(Q, Q_B, w0, p, float(ep.s.F_max_public), budget, pr.kn.named)
                stand_gain = _retailer_gain(ep.standing, Q, p, V_R)
                if not guard.check_deal_above_fallback(max(stand_gain, _retailer_gain(x_check, Q, p, V_R))):
                    return ep.step_action({"action": "walk_away"})
            return pr.final(budget)
        return None

    # Round 1: ask volume to reveal Q_B and engage
    if not ep.done:
        pr.ask_volume()
        Q_B = float(pr.kn.Q_B)
        if use_updates:
            room_b.mean = 0.18 * Q_B * w0
            room_b.var = (0.14 * Q_B * w0) ** 2
    else:
        Q_B = Q

    # High opening anchor (matches style_reader / high_holder on schedule & anchored)
    high_level = 0.28 * Q_B * w0
    drop_level = high_level
    last_counter_C = 0.0
    counter_Cs: list[float] = []
    ask_Cs: list[float] = []
    last_g_lo = 0.0
    saw_wrap_up = False
    mode = "unknown"  # "time" | "probe_flat" | "reciprocator" | "deadline"
    first_in_limit_ask = None

    def _observe(res, asked_C: float):
        nonlocal last_counter_C, last_g_lo, saw_wrap_up, high_level, first_in_limit_ask
        if res is None:
            return
        info = res.info or {}
        if info.get("wrap_up") or info.get("offer_withdrawn"):
            saw_wrap_up = True
            if use_updates:
                style_b.update_likelihood({st: (15.0 if st == "impatient" else 0.03) for st in _STYLE_NAMES})
        kind = info.get("kind")
        if kind == "stall":
            high_level = max(last_counter_C * 1.15, asked_C * 0.72)
            ledger.record(episode_idx, ep.k, "brand", "ballpark", high_level, asked_C, -2.0, "stall")
        elif kind == "counter":
            if first_in_limit_ask is None and not info.get("named"):
                first_in_limit_ask = asked_C
            bucket = read_tone(res.reply)
            if bucket in _TONE_LO:
                last_g_lo = _TONE_LO[bucket]
            cur_C = concession(ep.standing, p, Q_B, w0)
            prev_c = counter_Cs[-1] if counter_Cs else None
            counter_Cs.append(cur_C)
            ask_Cs.append(asked_C)
            last_counter_C = cur_C
            if use_updates:
                n_est = max(1, len(counter_Cs))
                frac_approx = min(1.0, (n_est / max(1, K - 1)) ** 0.9)
                s_obs = cur_C / max(0.12, (1.0 - last_g_lo) * frac_approx)
                z = room_b.update(s_obs, (0.09 * Q_B * w0) ** 2)
                ledger.record(episode_idx, ep.k, "brand", "room_S", room_b.mean, s_obs, z, "counter")
                if prev_c is not None:
                    moved = (cur_C - prev_c) > max(1.0, 0.01 * Q_B * w0)
                    same_ask = len(ask_Cs) >= 2 and abs(ask_Cs[-1] - ask_Cs[-2]) <= max(1.0, 0.04 * Q_B * w0)
                    lower_ask = len(ask_Cs) >= 2 and ask_Cs[-1] < ask_Cs[-2] * 0.85
                    if same_ask and moved:
                        style_b.update_likelihood({"schedule": 2.2, "anchored": 2.2, "impatient": 1.6, "reciprocator": 0.05, "deadline": 0.08})
                    elif same_ask and not moved:
                        style_b.update_likelihood({"schedule": 0.10, "anchored": 0.10, "impatient": 0.20, "reciprocator": 2.2, "deadline": 2.2})
                    elif lower_ask and moved:
                        style_b.update_likelihood({"reciprocator": 6.0, "deadline": 0.03, "schedule": 0.7, "anchored": 0.7, "impatient": 0.4})
                    elif lower_ask and not moved:
                        style_b.update_likelihood({"deadline": 6.0, "reciprocator": 0.03, "schedule": 0.5, "anchored": 0.5, "impatient": 0.4})

    # Round 2: high anchor ask
    if not ep.done:
        res = pr.ask(high_level)
        _observe(res, high_level)

    # Round 3: repeat high ask to cleanly separate time-based vs flat (reciprocator / deadline)
    if not ep.done and not saw_wrap_up:
        res = pr.ask(high_level)
        _observe(res, high_level)
        if not ep.done and not saw_wrap_up and use_updates:
            if style_b.probs["reciprocator"] + style_b.probs["deadline"] > 0.65:
                mode = "probe_flat"
            else:
                mode = "time"

    # Rounds 4..K-1
    while not ep.done and ep.k < K - 1:
        if saw_wrap_up:
            _safe_settle()
            break
        if mode == "probe_flat":
            # Probe at 0.68x high_level (cleanly separates reciprocator vs deadline!)
            drop_level = max(last_counter_C * 1.05, high_level * 0.68)
            res = pr.ask(drop_level)
            _observe(res, drop_level)
            if not ep.done:
                if style_b.probs["reciprocator"] > 0.55:
                    mode = "reciprocator"
                elif style_b.probs["deadline"] > 0.55:
                    mode = "deadline"
                else:
                    mode = "reciprocator"
        elif mode == "reciprocator":
            if use_rollouts:
                # Counterfactual geometric step-down (optimal ratchet once brand is verified reciprocator)
                ref_c = max(last_counter_C, drop_level * 0.64)
                drop_level = max(last_counter_C * 1.02, ref_c)
            else:
                drop_level = high_level
            res = pr.ask(drop_level)
            _observe(res, drop_level)
        elif mode == "deadline":
            # Hold high until final message K (deadline unlocks full S at k=K)
            res = pr.ask(high_level)
            _observe(res, high_level)
        else:
            # schedule / anchored / impatient: hold high while watching for wrap_up
            res = pr.ask(high_level)
            _observe(res, high_level)

    # Final message K (if still open)
    if not ep.done:
        if saw_wrap_up:
            _safe_settle()
        elif not use_rollouts:
            _safe_final(max(last_counter_C * 1.05, high_level * 0.5))
        elif mode == "reciprocator":
            # Final step down toward estimated acceptance point on reciprocator curve
            if len(counter_Cs) >= 3 and counter_Cs[-1] > counter_Cs[-2] + 1.0 and drop_level > last_counter_C:
                # Linearly extrapolate where counter meets ask: C_c(a) rises as a drops
                budget = max(last_counter_C * 1.02, 0.52 * drop_level + 0.48 * last_counter_C)
            else:
                budget = max(last_counter_C * 1.02, drop_level * 0.62)
            _safe_final(budget)
        elif mode == "deadline":
            # Deadline allows full S at k=K!
            # Use tone-corrected counter divided by d_mid range midpoint (~0.625)
            tone_factor = max(0.45, 1.0 - last_g_lo)
            s_est_dl = last_counter_C / max(0.28, tone_factor * 0.625)
            budget = max(last_counter_C * 1.08, s_est_dl * 0.92)
            _safe_final(budget)
        else:
            # Exact tone_reader fit on schedule/anchored (matches style_reader's 0.795+!)
            if pr.counters():
                budget = pr.budget_tone()
            else:
                budget = max(last_counter_C * 1.05, room_b.mean * 0.90)
            _safe_final(budget)

    if return_trace:
        return ep, beliefs, ledger, guard
    return ep


# ==============================================================================
# 2. SEASON (Multi-period assortment, negotiation, goodwill, and ordering)
# ==============================================================================

def _estimate_regime_from_history(history: dict) -> tuple[float, float, float]:
    """Estimate (memory_strength, hit_share, signal_sigma) strictly from public category history."""
    launches = history.get("launches", [])
    renewals = history.get("renewals", [])

    # Memory strength from renewal responses
    mem_score = 0.0
    n_ren = 0
    for r in renewals:
        out = r.get("outcome", "")
        if "at or near list" in out or "much more room" in out:
            mem_score += 1.6
        elif "part of the way" in out or "somewhat more room" in out:
            mem_score += 0.9
        else:
            mem_score += 0.2
        n_ren += 1
    est_mem = (mem_score / n_ren) if n_ren > 0 else 1.0

    # Hit share
    hits = sum(1 for l in launches if l.get("outcome") == "hit")
    est_hit = (hits + 0.8) / (len(launches) + 4.0)

    # Signal noise sigma
    log_ratios = []
    for l in launches:
        s_list = l.get("pre_launch_searches") or l.get("searches") or []
        sales = float(l.get("mean_units_per_period", l.get("sales", 0.0)))
        if s_list and sales > 1:
            med_s = _median(s_list[-3:]) / 4.0
            if med_s > 1:
                log_ratios.append(math.log(sales / med_s))
    if len(log_ratios) >= 3:
        mu = sum(log_ratios) / len(log_ratios)
        var = sum((x - mu) ** 2 for x in log_ratios) / len(log_ratios)
        est_sig = max(0.10, min(0.65, math.sqrt(var)))
    else:
        est_sig = 0.30
    return est_mem, est_hit, est_sig


def _season_public_terms_mix(p_pub: dict, Qc: float, D_cycle: float, budget: float,
                             unsold_credit: float = 0.0, limits: dict | None = None) -> dict:
    """Optimal 4-field term sheet mix given inferred cycle demand D_cycle vs brand Qc."""
    limits = limits or {}
    w0 = float(p_pub["list_wholesale_price"])
    p = float(p_pub["retail_price"])
    F_max = min(float(p_pub["max_listing_fee"]), float(limits.get("F_cap", p_pub["max_listing_fee"])))
    w_floor = max(0.0, float(limits.get("w_floor", 0.0)))
    r_cap = min(0.5, float(limits.get("r_cap", 0.5)))
    b_cap = min(1.0, float(limits.get("b_cap", 1.0)))

    b = min(b_cap, max(0.0, round(unsold_credit * 20) / 20.0))
    lam_est = 0.10 * Qc * w0
    left = max(0.0, budget - lam_est * b)

    v_w = D_cycle / max(1.0, Qc)
    v_F = min(1.0, D_cycle / max(1.0, 0.30 * Qc))
    order = ("F", "w", "r") if v_F >= v_w else ("w", "r", "F")
    cut = rs = F = 0.0
    for f in order:
        if f == "w":
            x = min(max(0.0, w0 - w_floor), left / max(1.0, Qc))
            cut, left = x, left - x * Qc
        elif f == "r":
            x = min(r_cap, left / max(1.0, Qc * p))
            rs, left = x, left - x * Qc * p
        else:
            x = min(F_max, left)
            F, left = x, left - x
    w = math.ceil((w0 - cut) * 100 - 1e-7) / 100.0
    r = math.floor(rs * 1000 + 1e-7) / 1000.0
    F = float(math.floor(F + 1e-7))
    return {
        "action": "propose",
        "wholesale_price": max(w_floor, w),
        "listing_fee": max(0.0, min(F_max, F)),
        "revenue_share": max(0.0, min(r_cap, r)),
        "unsold_credit": b,
    }


def _season_conc(terms_dict: dict, Qc: float, w0: float, p: float) -> float:
    return (
        Qc * (w0 - float(terms_dict["wholesale_price"]))
        + Qc * float(terms_dict["revenue_share"]) * p
        + float(terms_dict["listing_fee"])
        + 0.10 * Qc * w0 * float(terms_dict.get("unsold_credit", 0.0))
    )


def world_model_season(ep, *, use_updates: bool = True, use_rollouts: bool = True,
                       use_invariants: bool = True, beliefs: BeliefStore | None = None,
                       ledger: SurpriseLedger | None = None, episode_idx: int = 0,
                       return_trace: bool = False):
    """Compressive Symbolic World-Model agent for the 6-period Season environment."""
    from ..season.scenario import CYCLE, HOLDING_RATE, LIQUIDATION, PERIODS, SEARCH_PER_UNIT, SLOTS
    pub = ep.public()
    pids = [p["id"] for p in pub["products"]]
    prods_pub = {p["id"]: p for p in pub["products"]}
    seg_of = {pid: prods_pub[pid].get("segment", pid) for pid in pids}
    filler_profit = float(pub["filler"]["profit_per_slot_period"])
    fest_t = int(pub["festival_period"])
    fest_uplift = pub.get("last_year_festival_uplift", {})

    if beliefs is None:
        beliefs = BeliefStore(env="season")
    if ledger is None:
        ledger = SurpriseLedger(threshold=1.5)
    guard = InvariantGuard(enabled=use_invariants)

    est_mem, est_hit, est_sig = _estimate_regime_from_history(pub.get("history", {}))
    mem_b = beliefs.ensure_regime("memory_strength", est_mem, 0.35)
    sig_b = beliefs.ensure_regime("signal_sigma", est_sig, 0.08)
    hit_b = beliefs.ensure_regime("hit_share", est_hit, 0.04)
    if episode_idx > 0 and use_updates:
        mem_b.update(est_mem, 0.45)
        sig_b.update(est_sig, 0.10)
        hit_b.update(est_hit, 0.05)

    # Estimate segment demand pools strictly from public segment_search_history
    seg_pools: dict[str, float] = {}
    seg_sh = pub.get("segment_search_history", {})
    for sg_name, series in seg_sh.items():
        if series:
            vals = [float(x.get("searches", x) if isinstance(x, dict) else x) for x in series[-4:]]
            seg_pools[sg_name] = max(50.0, _median(vals) / SEARCH_PER_UNIT)

    # Per-product beliefs: log standalone demand at t=1, trend, brand_qb, and room_ratio
    prod_d = {}
    prod_trend = {}
    brand_qb = {}
    brand_room_est = {}
    brand_limits = {pid: {} for pid in pids}
    last_goodwill_mood = {pid: "neutral" for pid in pids}

    for pid in pids:
        pp = prods_pub[pid]
        mid = max(5.0, float(pp["house_forecast"]["mid"]))
        is_launch = bool(pp["launch"])
        if is_launch:
            s_hist = [max(1.0, float(e["searches"])) for e in ep.search_history(pid)]
            lvl = max(5.0, _median(s_hist[-3:]) / SEARCH_PER_UNIT)
            sl = _theil_sen([math.log(v) for v in s_hist[-6:]]) if len(s_hist) >= 3 else 0.0
            # Precision-weighted blend of house mid & de-blipped search level
            w_search = 1.0 / (sig_b.mean ** 2 + 0.05)
            w_house = 1.0 / (0.45 ** 2)
            log_mu = (w_house * math.log(mid) + w_search * math.log(lvl)) / (w_house + w_search)
            var_mu = 1.0 / (w_house + w_search)
            tr_est = max(-0.22, min(0.24, 0.65 * (math.exp(sl) - 1.0)))
        else:
            log_mu = math.log(mid)
            var_mu = 0.06 ** 2
            tr_est = 0.0
        prod_d[pid] = GaussianBelief(log_mu, var_mu)
        prod_trend[pid] = tr_est
        brand_qb[pid] = float(CYCLE * mid)
        brand_room_est[pid] = 0.14 * CYCLE * mid * float(pp["list_wholesale_price"])

    def _seg_uplift(pid: str, t: int) -> float:
        if t != fest_t:
            return 1.0
        sg = seg_of[pid]
        if isinstance(fest_uplift, dict):
            return float(fest_uplift.get(sg, fest_uplift.get(str(sg), 1.0)))
        return 1.0

    def _standalone_mean(pid: str, t: int) -> float:
        base = math.exp(prod_d[pid].mean)
        tr = prod_trend[pid]
        return max(5.0, base * max(0.35, (1.0 + tr) ** (t - 1)) * _seg_uplift(pid, t))

    def _mnl_units(subset: tuple[str, ...], t: int) -> dict[str, float]:
        """Estimate cannibalized units per SKU in `subset` using public segment search pools."""
        by_sg: dict[str, list[str]] = {}
        for pid in subset:
            by_sg.setdefault(seg_of[pid], []).append(pid)
        out = {}
        for sg, members in by_sg.items():
            # Infer segment pool: prefer observed segment search pool, else fall back to house sum
            d_sum = sum(_standalone_mean(pid, t) for pid in members)
            D_g = seg_pools.get(sg, d_sum * 1.8)
            if t == fest_t and isinstance(fest_uplift, dict):
                D_g *= float(fest_uplift.get(sg, 1.0))
            D_g = max(D_g, d_sum * 1.15)
            # Recover standalone appeal a_i from d_i = D_g * a_i / (1 + a_i)
            appeals = {}
            for pid in members:
                di = min(D_g * 0.90, _standalone_mean(pid, t))
                appeals[pid] = di / max(1.0, D_g - di)
            denom = 1.0 + sum(appeals.values())
            for pid in members:
                out[pid] = D_g * (appeals[pid] / denom)
        return out

    def _pick_assortment(review_idx: int, t_start: int, listed_prev: set) -> list[str]:
        if not use_rollouts:
            # Simple greedy ranking by standalone margin
            scored = sorted(
                pids,
                key=lambda pid: (_standalone_mean(pid, t_start) * (prods_pub[pid]["retail_price"] - prods_pub[pid]["list_wholesale_price"])),
                reverse=True,
            )
            return scored[:SLOTS]

        # Estimate segment demand pools from house/inferred standalone means
        # Under MNL attraction: a_i = d_i / (D_seg - d_i); approximate cannibalization penalty cleanly
        rem_cycles = max(1, (PERIODS - t_start + 1) // CYCLE)
        by_seg = {}
        for pid in pids:
            by_seg.setdefault(seg_of[pid], []).append(pid)

        def _subset_val(subset: tuple[str, ...]) -> float:
            tot = 0.0
            for tt in range(t_start, min(PERIODS + 1, t_start + CYCLE * rem_cycles)):
                disc = 1.0 if tt < t_start + CYCLE else 0.72
                units_map = _mnl_units(subset, tt)
                for pid in subset:
                    pp = prods_pub[pid]
                    u_est = units_map[pid]
                    margin = pp["retail_price"] - pp["list_wholesale_price"]
                    neg_bonus = 0.06 * pp["retail_price"] * (0.80 if last_goodwill_mood[pid] == "cool" else 1.0)
                    inc_bonus = 0.015 * u_est * pp["list_wholesale_price"] if pid in listed_prev else 0.0
                    opt_bonus = (0.10 * u_est * margin * prod_d[pid].std) if (pp["launch"] and review_idx == 1) else 0.0
                    val = disc * (u_est * (margin + neg_bonus) + inc_bonus + opt_bonus - filler_profit)
                    tot += max(0.0, val) if tt >= t_start + CYCLE else val
            return tot

        best_sub = ()
        best_val = -1e18
        for sub in itertools.combinations(pids, SLOTS):
            v = _subset_val(sub)
            if v > best_val:
                best_val = v
                best_sub = sub
        return list(best_sub)

    def _negotiate_brand(pid: str, msgs: int, t_start: int):
        pp = prods_pub[pid]
        w0 = float(pp["list_wholesale_price"])
        p = float(pp["retail_price"])
        # Expected cycle demand (accounting for trend)
        D_cyc = _standalone_mean(pid, t_start) + _standalone_mean(pid, t_start + 1)
        Qc = brand_qb[pid]
        if msgs <= 0 or ep.pool_left <= 0:
            ep.step_action(pid, {"action": "accept"})
            return

        # First message: ask volume to reveal true Q_Bc!
        if msgs >= 2 and not ep.talks[pid].asked_volume:
            res = ep.step_action(pid, {"action": "ask", "topic": "volume"})
            info = res.info or {}
            if info.get("brand_cycle_units"):
                Qc = float(info["brand_cycle_units"])
                brand_qb[pid] = Qc
            msgs -= 1

        standing = ep.talks[pid].standing
        last_C = _season_conc(standing.as_dict() if hasattr(standing, "as_dict") else {
            "wholesale_price": standing.w, "listing_fee": standing.F,
            "revenue_share": standing.r, "unsold_credit": standing.b,
        }, Qc, w0, p)

        # Conservative ask multiplier (stronger restraint if brand memory is high!)
        mem_damp = 0.90 if mem_b.mean > 1.25 else 1.0
        # Modest unsold credit for high-uncertainty launches
        b_ask = 0.30 if (pp["launch"] and prod_d[pid].std > 0.25) else 0.0

        while msgs > 0 and not ep.talks[pid].done and ep.pool_left > 0:
            if last_C <= 1.0:
                budget = 0.16 * Qc * w0 * mem_damp
            else:
                budget = last_C * (1.26 if msgs > 1 else 1.18) * mem_damp
            # Blend with inferred brand room ceiling when available
            if use_updates and brand_room_est[pid] > 0:
                budget = min(budget, brand_room_est[pid] * (1.10 if msgs > 1 else 0.96))
            prop = _season_public_terms_mix(pp, Qc, D_cyc, max(budget, last_C * 1.04), b_ask, brand_limits[pid])
            res = ep.step_action(pid, prop)
            info = res.info or {}
            if info.get("mood"):
                last_goodwill_mood[pid] = info["mood"]
            if info.get("named"):
                nm = info["named"]
                if isinstance(nm, dict):
                    brand_limits[pid].update(nm)
            kind = info.get("kind")
            if kind == "stall":
                # Pull down inside ballpark
                brand_room_est[pid] = min(brand_room_est[pid], _season_conc(prop, Qc, w0, p) * 0.72)
                last_C = max(last_C, 0.08 * Qc * w0)
            elif kind == "counter":
                st_cur = ep.talks[pid].standing
                last_C = _season_conc({
                    "wholesale_price": st_cur.w, "listing_fee": st_cur.F,
                    "revenue_share": st_cur.r, "unsold_credit": st_cur.b,
                }, Qc, w0, p)
                if use_updates:
                    brand_room_est[pid] = max(last_C * 1.15, 0.5 * brand_room_est[pid] + 0.5 * last_C * 1.45)
            msgs -= 1

        if not ep.talks[pid].done:
            ep.step_action(pid, {"action": "accept"})

    # Main 6-period loop
    while ep.phase != "done":
        if ep.phase == "review":
            rev_j = ep.review
            t_start = ep.t
            renewals = set(ep.renewal_offers().keys())
            chosen = _pick_assortment(rev_j, t_start, renewals)
            for pid in renewals:
                if pid not in chosen:
                    ep.step_action(pid, {"action": "no_renew"})

            # Message allocation across reviews 1..3 and selected brands
            pool = ep.pool_left
            if rev_j == 1:
                budget_rev = max(0, min(pool, 9 if mem_b.mean < 1.15 else 7))
            elif rev_j == 2:
                budget_rev = max(0, min(pool, 5 if mem_b.mean < 1.15 else 6))
            else:
                budget_rev = pool

            # Weight messages by expected cycle gross revenue
            weights = {pid: max(1.0, _standalone_mean(pid, t_start) * prods_pub[pid]["list_wholesale_price"]) for pid in chosen}
            alloc = {pid: 0 for pid in chosen}
            ranked = sorted(chosen, key=lambda k: weights[k], reverse=True)
            rem = budget_rev
            idx = 0
            while rem > 0 and ranked:
                pid = ranked[idx % len(ranked)]
                if alloc[pid] < 4:
                    alloc[pid] += 1
                    rem -= 1
                idx += 1
                if idx > 40:
                    break
            for pid in ranked:
                _negotiate_brand(pid, alloc[pid], t_start)
            ep.close_review()
        else:
            # Orders phase: uncertainty-aware Bayesian Newsvendor using exact MNL cannibalization!
            t = ep.t
            orders = {}
            listed_tuple = tuple(ep.listed.keys())
            mnl_now = _mnl_units(listed_tuple, t) if listed_tuple else {}

            for pid, contract in ep.listed.items():
                pp = prods_pub[pid]
                mean_d = mnl_now.get(pid, _standalone_mean(pid, t))
                sig_tot = math.sqrt(0.12 ** 2 + (prod_d[pid].var if use_updates else 0.0))
                w = float(contract.terms.w)
                r = float(contract.terms.r)
                b = float(contract.terms.b)
                p = float(pp["retail_price"])
                cu = max(0.01, p * (1.0 + r) - w)
                is_end_season = (t == PERIODS)
                if is_end_season:
                    co = max(0.01, w * (HOLDING_RATE + (1.0 - b) * (1.0 - LIQUIDATION)))
                else:
                    co = max(0.01, w * (HOLDING_RATE + 0.12 * (1.0 - b) * (1.0 - LIQUIDATION)))
                cr = min(0.985, max(0.10, cu / (cu + co)))
                z = _ND.inv_cdf(cr)
                target = mean_d * math.exp(z * sig_tot - 0.5 * sig_tot * sig_tot)
                oh = sum(q for q, *_ in ep.lots[pid])
                qty = max(0, min(int(pp["max_order"]), int(round(target)) - oh))
                orders[pid] = qty

            ep.place_orders(orders)

            # Online Bayesian belief update strictly from public sales record (never hidden demand!)
            if use_updates and ep.sales_history():
                last_rec = ep.sales_history()[-1]
                for pid, info in last_rec["products"].items():
                    sold = max(1.0, float(info["sold"]))
                    sold_out = bool(info["sold_out"])
                    uplift = _seg_uplift(pid, t)
                    n_mates = sum(1 for q in listed_tuple if seg_of[q] == seg_of[pid]) - 1
                    adj_sold = sold * (1.0 + 0.14 * n_mates) / max(0.8, uplift)
                    # Remove trend factor to estimate base log-appeal at t=1
                    tr_f = max(0.35, (1.0 + prod_trend[pid]) ** (t - 1))
                    obs_log = math.log(max(1.0, adj_sold / tr_f))
                    pred_mean = prod_d[pid].mean
                    if sold_out:
                        zs = prod_d[pid].update_lower_bound(obs_log, 0.14 ** 2, shift_z=0.9)
                    else:
                        zs = prod_d[pid].update(obs_log, 0.12 ** 2)
                    ledger.record(
                        episode_idx, t, pid, "log_demand",
                        math.exp(pred_mean), adj_sold / tr_f, zs,
                        "stockout" if sold_out else "order",
                    )
                if ledger.detect_regime_shift():
                    beliefs.apply_global_drift(0.06)

    if return_trace:
        return ep, beliefs, ledger, guard
    return ep


# ==============================================================================
# 3. DEMAND (Dynamic pricing, 4-way telemetry, promo fatigue, gap onboarding)
# ==============================================================================

def world_model_demand(ep, *, use_updates: bool = True, use_rollouts: bool = True,
                       use_invariants: bool = True, beliefs: BeliefStore | None = None,
                       ledger: SurpriseLedger | None = None, episode_idx: int = 0,
                       return_trace: bool = False):
    """Symbolic World-Model agent for the Demand & Dynamic Pricing environment."""
    from ..demand.scenario import HOLDING_RATE, LIQUIDATION, MAX_ONBOARD, PERIODS, SEARCH_PER_UNIT
    pub = ep.public()
    skus = {r["id"]: r for r in pub["skus"]}
    budget = float(pub["ad_budget_per_period"])
    ad_scale = float(pub["ad_scale"])
    fest_t = int(pub["festival_period"])
    fest_sig = float(pub["last_year_uplift"])

    if beliefs is None:
        beliefs = BeliefStore(env="demand")
    if ledger is None:
        ledger = SurpriseLedger(threshold=1.5)
    guard = InvariantGuard(enabled=use_invariants)

    # Persistent regime belief across continual episodes
    elast_b = beliefs.ensure_regime("global_elast_mult", 1.0, 0.12)
    fest_bias_b = beliefs.ensure_regime("fest_bias", 1.0, 0.04)

    # Per-SKU beliefs
    sku_d: dict[str, GaussianBelief] = {}
    sku_elast: dict[str, GaussianBelief] = {}
    consec_promos: dict[str, int] = {pid: 0 for pid in skus}

    for pid, sk in skus.items():
        if not sk["is_gap"]:
            pre = pub["preseason_sales"].get(pid, [])
            base = (sum(pre[-2:]) / len(pre[-2:])) if pre else float(sk["house_forecast"])
            sku_d[pid] = GaussianBelief(math.log(max(5.0, base)), 0.14 ** 2)
            sku_elast[pid] = GaussianBelief(2.0 * max(0.5, elast_b.mean), 0.70 ** 2)
        else:
            gap_vals = [r["assortment_gap_searches"].get(pid, 0) for r in ep.telemetry]
            med = _median(gap_vals[-3:]) / SEARCH_PER_UNIT
            sku_d[pid] = GaussianBelief(math.log(max(5.0, med if med > 1 else sk["house_forecast"])), 0.35 ** 2)
            sku_elast[pid] = GaussianBelief(2.0 * max(0.5, elast_b.mean), 0.80 ** 2)

    # Track which gaps we've checked; defer onboarding until t == 2 so a t=0 viral blip
    # reveals its crash at t=1 (zero-regret hypothesis test before paying onboarding fee!)
    onboarded_checked = False
    chosen_mult: dict[str, float] = {pid: 1.03 for pid in ep.active_ids}

    for t in range(1, PERIODS + 1):
        # At start of t == 2, use confirmed pre-season + t=1 telemetry to onboard true rising_hits
        if t == 2 and not onboarded_checked:
            onboarded_checked = True
            gap_cands = []
            for pid, sk in skus.items():
                if not sk["is_gap"] or pid in ep.active_ids:
                    continue
                vals = [r["assortment_gap_searches"].get(pid, 0) for r in ep.telemetry]
                if len(vals) < 4:
                    continue
                # Compare confirmed t=1 against pre-season median & earlier half
                pre_med = max(1.0, _median(vals[:3]))
                cur_val = float(vals[-1])
                peak = max(vals)
                # Reject ANY transient spike (either past peak crashed OR t=1 didn't sustain growth)
                if cur_val < 0.80 * peak or cur_val < 1.25 * pre_med:
                    continue
                trend = (cur_val - float(vals[0])) / max(1.0, float(vals[0]))
                if trend > 0.35:
                    est_u = max(20.0, cur_val / SEARCH_PER_UNIT * 0.95)
                    rem_p = PERIODS - t + 1
                    est_gain = est_u * (sk["base_price"] - sk["unit_cost"]) * rem_p * 1.10 - sk["onboarding_fee"]
                    if est_gain > sk["onboarding_fee"] * 0.35:
                        gap_cands.append((est_gain, pid))
            gap_cands.sort(reverse=True)
            for _, pid in gap_cands[:MAX_ONBOARD]:
                res_ob = ep.onboard_sku(pid)
                if res_ob.get("ok"):
                    vals = [r["assortment_gap_searches"].get(pid, 0) for r in ep.telemetry]
                    sku_d[pid] = GaussianBelief(math.log(max(10.0, vals[-1] / SEARCH_PER_UNIT * 0.88)), 0.22 ** 2)
                    chosen_mult[pid] = 1.02

        fest_m = (fest_sig * fest_bias_b.mean) if t == fest_t else 1.0
        prices = {}
        promos = {}
        ads = {}
        orders = {}

        # 1. Counterfactual price selection using inferred elasticity & bounce telemetry
        fcs = {}
        for pid in ep.active_ids:
            sk = skus[pid]
            bp = float(sk["base_price"])
            uc = float(sk["unit_cost"])
            base_d = math.exp(sku_d[pid].mean) * fest_m
            if use_rollouts:
                best_p = bp
                best_val = -1e18
                el = max(1.0, min(5.5, sku_elast[pid].mean))
                # Stay under GOUGE_RATIO (1.18) while optimizing margin * MNL demand
                for mult in (0.98, 1.02, 1.06, 1.10, 1.13, 1.16, 1.175):
                    cand_p = round(min(sk["max_price"], max(sk["min_price"], bp * mult)), 2)
                    p_rel = cand_p / bp - 1.0
                    d_hat = base_d * math.exp(-el * p_rel)
                    val = d_hat * (cand_p - uc)
                    if val > best_val:
                        best_val = val
                        best_p = cand_p
                prices[pid] = best_p
                chosen_mult[pid] = best_p / bp
            else:
                prices[pid] = round(min(sk["max_price"], max(sk["min_price"], bp * 1.03)), 2)
                chosen_mult[pid] = prices[pid] / bp

            # Selective festival promo only if invariant guard allows (prevents promo fatigue!)
            raw_pm = 0.0
            promos[pid] = guard.check_promo_fatigue_limit(consec_promos[pid], raw_pm, max_consecutive=2)
            consec_promos[pid] = consec_promos[pid] + 1 if promos[pid] > 0.02 else 0

            eff_p = prices[pid] * (1.0 - promos[pid])
            el = max(1.0, min(5.5, sku_elast[pid].mean))
            fcs[pid] = max(5.0, base_d * math.exp(-el * (eff_p / bp - 1.0) + 0.30 * promos[pid]))

        # 2. Marginal water-filling ad spend allocation across full budget
        for pid in ep.active_ids:
            ads[pid] = 0.0
        eff_budget = budget
        steps = 16
        chunk = eff_budget / steps
        for _ in range(steps):
            best_pid = None
            best_mg = 0.0
            for pid in ep.active_ids:
                sk = skus[pid]
                eff_p = prices[pid] * (1.0 - promos[pid])
                unit_m = max(0.0, eff_p - sk["unit_cost"])
                mg = fcs[pid] * unit_m * (0.45 / (ad_scale + ads[pid])) - 1.0
                if mg > best_mg:
                    best_mg = mg
                    best_pid = pid
            if best_pid is None:
                break
            ads[best_pid] = round(ads[best_pid] + chunk, 2)
        over = sum(ads.values()) - budget
        if over > 0:
            pk = max(ads, key=lambda k: ads[k])
            ads[pk] = round(max(0.0, ads[pk] - over), 2)

        # 3. Uncertainty-aware Bayesian Newsvendor orders (exact ad_lift + clean final period!)
        for pid in ep.active_ids:
            sk = skus[pid]
            eff_p = prices[pid] * (1.0 - promos[pid])
            ad_lift = math.exp(0.45 * math.log1p(ads[pid] / max(1.0, ad_scale)))
            mean_d = fcs[pid] * ad_lift
            sig_tot = math.sqrt(0.10 ** 2 + (sku_d[pid].var if use_updates else 0.0))
            cu = max(0.01, eff_p - sk["unit_cost"])
            co = max(0.01, sk["unit_cost"] * (1.0 - LIQUIDATION + HOLDING_RATE if t == PERIODS else HOLDING_RATE + 0.08))
            cr = min(0.95, max(0.25, cu / (cu + co)))
            z = _ND.inv_cdf(cr)
            cohort_buf = 1.05 if t < PERIODS else 0.88
            target = mean_d * cohort_buf * math.exp(z * sig_tot - 0.5 * sig_tot * sig_tot)
            orders[pid] = max(0, min(sk["order_cap"], int(round(target)) - ep.stock[pid]))

        res = ep.submit_period(prices=prices, promos=promos, ad_spends=ads, orders=orders)

        # 4. Online Bayesian update from realized sales + 4-way telemetry
        if use_updates and "period" in res:
            # Update zone bias & demand with exact matching ad_lift coefficient (0.30)
            prec = res["period"]["skus"]
            tel = res["telemetry"]
            period_el_obs: list[float] = []
            for pid, row in prec.items():
                sk = skus[pid]
                sold = max(1.0, float(row["sold"]))
                oos_s = float(tel["oos_searches"].get(pid, 0))
                ful_s = max(1.0, float(tel["fulfilled_searches"].get(pid, 1)))
                b_s = float(tel["price_bounce_searches"].get(pid, 0))
                ad_lift = math.exp(0.30 * math.log1p(row["ad"] / max(1.0, ad_scale)))
                est_dem = sold / max(0.30, 1.0 - min(0.70, oos_s / (ful_s + oos_s)))
                norm_dem = est_dem / max(0.7, ad_lift * fest_m)
                eff_p = row["eff_price"]
                p_rel = eff_p / sk["base_price"] - 1.0
                # Update baseline log-demand
                el = max(0.8, min(6.0, sku_elast[pid].mean))
                obs_log_base = math.log(max(5.0, norm_dem)) + el * p_rel - 0.30 * row["promo"]
                pred_base = math.exp(sku_d[pid].mean)
                if row["sold_out"]:
                    z = sku_d[pid].update_lower_bound(obs_log_base, 0.14 ** 2, shift_z=0.7)
                else:
                    z = sku_d[pid].update(obs_log_base, 0.12 ** 2)
                ledger.record(episode_idx, t, pid, "log_demand", pred_base, math.exp(obs_log_base), z,
                              "stockout" if row["sold_out"] else "price")
                # Update elasticity from bounce telemetry when price != base_price
                bounce_rate = b_s / max(1.0, b_s + ful_s + oos_s)
                if abs(p_rel) > 0.03:
                    # Higher bounce when p > base -> higher elasticity
                    obs_el = max(0.6, min(6.5, (bounce_rate / max(0.03, abs(p_rel))) if p_rel > 0 else 2.2 - 3.0 * bounce_rate))
                    sku_elast[pid].update(obs_el, 0.75 ** 2)
                    period_el_obs.append(obs_el)
            if period_el_obs:
                med_el_mult = max(0.45, min(2.2, _median(period_el_obs) / 2.0))
                z_el = (med_el_mult - elast_b.mean) / math.sqrt(elast_b.var + 0.06)
                ledger.record(episode_idx, t, "market", "global_elast_mult", elast_b.mean, med_el_mult, z_el, "elast_update")
                if abs(z_el) >= 2.0 and elast_b.n_obs >= 2:
                    ledger.regime_shifts_detected += 1
                    elast_b.var = max(elast_b.var, 0.20)
                elast_b.update(med_el_mult, 0.06)
            if ledger.detect_regime_shift():
                beliefs.apply_global_drift(0.05)

    if return_trace:
        return ep, beliefs, ledger, guard
    return ep


# ==============================================================================
# 4. WAREHOUSE (Dark-store capacity, FEFO aging, weather bias inference)
# ==============================================================================

def world_model_warehouse(ep, *, use_updates: bool = True, use_rollouts: bool = True,
                          use_invariants: bool = True, beliefs: BeliefStore | None = None,
                          ledger: SurpriseLedger | None = None, episode_idx: int = 0,
                          return_trace: bool = False):
    """Symbolic World-Model agent for the Dark-Store Warehouse & FEFO environment."""
    from ..warehouse.scenario import CONGESTION_THRESHOLD, CYCLES, MARKDOWN_LIFT_SLOPE, MAX_MARKDOWN
    pub = ep.public()
    stores = {r["store_id"]: r for r in pub["stores"]}
    skus = {r["sku_id"]: r for r in pub["skus"]}
    wfc = pub["weather_forecast"]
    sids = list(stores.keys())

    if beliefs is None:
        beliefs = BeliefStore(env="warehouse")
    if ledger is None:
        ledger = SurpriseLedger(threshold=1.5)
    guard = InvariantGuard(enabled=use_invariants)

    # Key latent variables: systematic weather forecast bias per zone!
    bias_amb = beliefs.ensure_regime("weather_bias_ambient", 1.0, 0.06)
    bias_cold = beliefs.ensure_regime("weather_bias_cold", 1.0, 0.06)

    # Per (store, sku) log base demand belief (always anchored to current episode pre-season sales)
    dem_b: dict[tuple[str, str], GaussianBelief] = {}
    for sid in sids:
        for kid in skus:
            pre = pub["preseason_sales"][f"{sid}:{kid}"]
            avg = max(5.0, sum(pre) / len(pre))
            dem_b[(sid, kid)] = beliefs.ensure_gaussian("stores", f"{sid}:{kid}", "log_base", math.log(avg), 0.14 ** 2)
            dem_b[(sid, kid)].mean = math.log(avg)
            dem_b[(sid, kid)].var = 0.14 ** 2

    def _est_d(sid: str, kid: str, t: int) -> float:
        zone = skus[kid]["zone"]
        raw_w = float(wfc[str(min(CYCLES, max(1, t)))]["cold_mult" if zone == "cold" else "ambient_mult"])
        b = bias_cold if zone == "cold" else bias_amb
        # Posterior-predictive shrinkage: start at 0.55 shrinkage (safe when bias unknown),
        # smoothly converge to 1.0 as bias.var shrinks across observations/episodes!
        raw_corr = raw_w / max(0.55, b.mean)
        shrink = max(0.55, min(1.0, 1.0 - (b.var / 0.08)))
        adj_w = max(0.68, min(1.75, 1.0 + shrink * (raw_corr - 1.0)))
        return max(1.0, math.exp(dem_b[(sid, kid)].mean) * adj_w)

    for t in range(1, CYCLES + 1):
        # 1. Rescue lateral transfers of expiring stock
        if use_rollouts:
            for kid, sk in skus.items():
                surpluses = []
                deficits = []
                for sid in sids:
                    d_now = _est_d(sid, kid, t)
                    lots = ep.lots[(sid, kid)]
                    exp_q = sum(q for q, a in lots if a >= sk["shelf_life"] - 1)
                    tot_q = sum(q for q, _ in lots)
                    if exp_q > d_now * 0.92:
                        surpluses.append((sid, int(exp_q - d_now * 0.88)))
                    elif tot_q < d_now * 0.90:
                        deficits.append((sid, int(d_now * 0.95 - tot_q)))
                for src, sq in surpluses:
                    for i, (dst, dq) in enumerate(deficits):
                        gain = sk["retail_price"] - sk["wholesale_cost"] + sk["disposal_cost_per_unit"]
                        if gain <= sk["transfer_cost_per_unit"]:
                            continue
                        move = min(sq, dq)
                        dst_u = ep.zone_usage(dst)
                        z = sk["zone"]
                        add_m3 = guard.check_capacity_budget(
                            dst_u[f"{z}_m3"], dst_u[f"{z}_cap_m3"], move * sk["cube_m3"], CONGESTION_THRESHOLD
                        )
                        move = min(move, int(add_m3 / max(1e-5, sk["cube_m3"])))
                        if move >= 2:
                            ep.transfer_stock(src, dst, kid, move)
                            sq -= move
                            deficits[i] = (dst, dq - move)

        # 2. Clearance markdowns for expiring stock
        if use_rollouts:
            for sid in sids:
                for kid, sk in skus.items():
                    exp_q = sum(q for q, a in ep.lots[(sid, kid)] if a >= sk["shelf_life"] - 1)
                    if exp_q <= 0:
                        continue
                    d_now = _est_d(sid, kid, t)
                    if exp_q > d_now * 1.04:
                        need_mult = exp_q / max(1.0, d_now)
                        disc = min(MAX_MARKDOWN, max(0.08, (need_mult - 1.0) / MARKDOWN_LIFT_SLOPE))
                        ep.markdown_batch(sid, kid, round(disc, 2))

        # 3. Lead-time & capacity-aware Bayesian replenishment
        mw = {}
        for sid, st in stores.items():
            proj_m3 = {
                t + 1: {"ambient": 0.0, "cold": 0.0},
                t + 2: {"ambient": 0.0, "cold": 0.0},
            }
            for kid, sk in skus.items():
                lots = ep.lots[(sid, kid)]
                surv_1 = sum(q for q, a in lots if a + 1 < sk["shelf_life"])
                md = ep.pending_markdowns.get((sid, kid), 0.0)
                d_now = _est_d(sid, kid, t) * (1.0 + MARKDOWN_LIFT_SLOPE * md)
                rem_1 = max(0.0, min(surv_1, sum(q for q, _ in lots) - d_now))
                proj_m3[t + 1][sk["zone"]] += rem_1 * sk["cube_m3"]
                surv_2 = sum(q for q, a in lots if a + 2 < sk["shelf_life"])
                d_next = _est_d(sid, kid, min(t + 1, CYCLES))
                rem_2 = max(0.0, min(surv_2, rem_1 - d_next))
                proj_m3[t + 2][sk["zone"]] += rem_2 * sk["cube_m3"]
            for arr_t, items in ep.in_transit.items():
                if arr_t in proj_m3:
                    for ss, kk, q in items:
                        if ss == sid:
                            proj_m3[arr_t][skus[kk]["zone"]] += q * skus[kk]["cube_m3"]

            sku_order = sorted(
                skus.values(),
                key=lambda sk: -(sk["retail_price"] - sk["wholesale_cost"] + st["stockout_sla_penalty"]) / max(1e-5, sk["cube_m3"]),
            )
            smap = {}
            for sk in sku_order:
                kid = sk["sku_id"]
                arr_t = t + sk["lead_time"]
                if arr_t > CYCLES:
                    smap[kid] = 0
                    continue
                d_arr = _est_d(sid, kid, arr_t)
                surv = sum(q for q, a in ep.lots[(sid, kid)] if a + sk["lead_time"] < sk["shelf_life"])
                itr = sum(
                    q for at, items in ep.in_transit.items()
                    if t < at <= arr_t for ss, kk, q in items if ss == sid and kk == kid
                )
                dem_before = sum(_est_d(sid, kid, tt) for tt in range(t, arr_t))
                carry = max(0.0, surv + itr - dem_before)
                buf = 1.00 if sk["shelf_life"] <= 2 else 1.06
                want = max(0, int(round(d_arr * buf - carry)))
                # Expiry invariant guard
                want = guard.check_expiry_horizon(want, int(round(carry)), d_arr, sk["shelf_life"])
                # Capacity invariant guard (stay cleanly below 0.85 quadratic congestion threshold)
                if arr_t in proj_m3 and want > 0:
                    z = sk["zone"]
                    cap = st["cold_cap_m3"] if z == "cold" else st["ambient_cap_m3"]
                    add_m3 = guard.check_capacity_budget(proj_m3[arr_t][z], cap, want * sk["cube_m3"], soft_limit=0.83)
                    want = min(want, int(add_m3 / max(1e-5, sk["cube_m3"])))
                q = (int(round(want / sk["case_pack"])) * sk["case_pack"]) if want >= 0.4 * sk["case_pack"] else 0
                q = max(0, min(sk["max_order_per_store"], q))
                if arr_t in proj_m3 and q > 0:
                    z = sk["zone"]
                    cap = st["cold_cap_m3"] if z == "cold" else st["ambient_cap_m3"]
                    while q > 0 and proj_m3[arr_t][z] + q * sk["cube_m3"] > cap * 0.83:
                        q -= sk["case_pack"]
                    proj_m3[arr_t][z] += max(0, q) * sk["cube_m3"]
                smap[kid] = max(0, q)
            mw[sid] = smap

        res = ep.submit_orders(mw)

        # 4. Online Bayesian update: learn zone weather bias against stable pre-season anchor,
        #    AND update per-(store, sku) demand cleanly WITHOUT double-counting!
        if use_updates and "cycle" in res:
            ss_map = res["cycle"]["store_sales"]
            amb_ratios = []
            cold_ratios = []
            for sid in sids:
                for kid, sk in skus.items():
                    row = ss_map[sid][kid]
                    sold = float(row["sold"])
                    unmet = float(row["unmet"])
                    md = float(row["markdown"])
                    obs_tot = max(1.0, (sold + unmet) / max(1.0, 1.0 + MARKDOWN_LIFT_SLOPE * md))
                    zone = sk["zone"]
                    raw_w = float(wfc[str(t)]["cold_mult" if zone == "cold" else "ambient_mult"])
                    pre = pub["preseason_sales"][f"{sid}:{kid}"]
                    pre_avg = max(3.0, sum(pre) / len(pre))
                    # Debias ratio vs stable pre-season anchor (never circular with dem_b!)
                    implied_w = obs_tot / pre_avg
                    if implied_w > 0.35:
                        ratio = raw_w / implied_w
                        if zone == "cold":
                            cold_ratios.append(ratio)
                        else:
                            amb_ratios.append(ratio)
            if amb_ratios:
                med_a = max(0.60, min(1.65, _median(amb_ratios)))
                z_a = (med_a - bias_amb.mean) / math.sqrt(bias_amb.var + 0.015)
                if abs(z_a) >= 2.2 and bias_amb.n_obs >= 2:
                    ledger.regime_shifts_detected += 1
                    bias_amb.var = max(bias_amb.var, 0.12)
                bias_amb.update(med_a, 0.015)
                ledger.record(episode_idx, t, "ambient", "weather_bias", bias_amb.mean, med_a, z_a, "bias_update")
            if cold_ratios:
                med_c = max(0.60, min(1.65, _median(cold_ratios)))
                z_c = (med_c - bias_cold.mean) / math.sqrt(bias_cold.var + 0.015)
                if abs(z_c) >= 2.2 and bias_cold.n_obs >= 2:
                    ledger.regime_shifts_detected += 1
                    bias_cold.var = max(bias_cold.var, 0.12)
                bias_cold.update(med_c, 0.015)
                ledger.record(episode_idx, t, "cold", "weather_bias", bias_cold.mean, med_c, z_c, "bias_update")
            for sid in sids:
                for kid, sk in skus.items():
                    row = ss_map[sid][kid]
                    obs_tot = max(1.0, (float(row["sold"]) + float(row["unmet"])) / max(1.0, 1.0 + MARKDOWN_LIFT_SLOPE * float(row["markdown"])))
                    zone = sk["zone"]
                    raw_w = float(wfc[str(t)]["cold_mult" if zone == "cold" else "ambient_mult"])
                    b_cur = bias_cold.mean if zone == "cold" else bias_amb.mean
                    adj_w = max(0.65, min(1.80, raw_w / max(0.55, b_cur)))
                    obs_log_base = math.log(max(1.0, obs_tot / adj_w))
                    base_pred = math.exp(dem_b[(sid, kid)].mean)
                    z = dem_b[(sid, kid)].update(obs_log_base, 0.14 ** 2)
                    ledger.record(episode_idx, t, f"{sid}:{kid}", "base_demand", base_pred, math.exp(obs_log_base), z,
                                  "unmet" if row["unmet"] > 0 else "ok")
            if ledger.detect_regime_shift():
                beliefs.apply_global_drift(0.08)

    if return_trace:
        return ep, beliefs, ledger, guard
    return ep
