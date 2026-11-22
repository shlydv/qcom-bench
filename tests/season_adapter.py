"""A SeasonEpisode look-alike that talks to the engine ONLY through the season tool layer.

The three strategy players (and any legal season player) are written against SeasonEpisode's public
API. `ToolBackedEpisode` implements that API by calling `call_tool` and reading only the JSON the
tools return (kept in the round trip: every result is JSON-encoded and decoded). If a player gives
the same season through this adapter as on the engine directly, the tools expose everything a legal
player uses and change nothing.
"""

import json
from types import SimpleNamespace

from one_deal.season.brand import STerms
from one_deal.season.scenario import K_REVIEW, PRESEASON
from one_deal.season.tools import SeasonToolEpisode, call_tool


def _st(x):
    return STerms(*x)


class _Scn:
    """The public scenario view built from get_season / get_history only."""

    def __init__(self, season, history, seed):
        self.seed = seed
        self._seas = season
        self.history = history
        cols = season["cols"]
        self._rows = {r[0]: dict(zip(cols, r)) for r in season["products"]}
        self.product_ids = tuple(r[0] for r in season["products"])
        self.festival_period = season["festival_t"]
        self.filler_profit = season["filler"]["profit"]
        self.segment_names = tuple(season["segments"])

    def product_public(self, pid):
        r = self._rows[pid]
        return {"id": pid, "product": r["name"], "launch": r["status"] == "launch", "brand_type": r["brand"],
                "status": r["status"], "retail_price": r["price"], "list_wholesale_price": r["list_w"],
                "house_forecast": {"low": r["lo"], "mid": r["mid"], "high": r["hi"]},
                "max_listing_fee": r["max_fee"], "max_order": r["max_order"], "segment": r["segment"]}

    def segment_name(self, pid):
        return self._rows[pid]["segment"]


class ToolBackedEpisode:
    def __init__(self, seed):
        self.inner = SeasonToolEpisode(seed)          # the engine behind the tools; read ONLY through call_tool
        self.calls = 0
        season = self._call("get_season", {})
        history = self._call("get_history", {})
        self.s = _Scn(season, history, seed)
        self._season = season
        self.t, self.review, self.phase = 1, 1, "review"
        self.pool_left = season["pool"]
        self.listed = {}
        self.talks = {}
        self.periods = []          # [{"period", "products": {pid: {...}}}]
        self._renewals = {}
        self._signed = {}
        self._searches = None
        self._seg_searches = None
        self._refresh_review()

    # ---- the only channel to the engine
    def _call(self, name, args):
        self.calls += 1
        return json.loads(json.dumps(call_tool(self.inner, name, args)))

    # ---- state mirrored from tool results
    def _refresh_review(self):
        st = self._call("get_status", {})
        off = self._call("get_offers", {})
        self.phase, self.t, self.review, self.pool_left = st["phase"], st["t"], st["review"], st["pool_left"]
        self._signed = st.get("signed", {})
        cols = off["cols"]
        self.talks = {}
        self._renewals = {}
        for row in off["rows"]:
            d = dict(zip(cols, row))
            named = {k: v for k, v in (d["named_limits"] or {}).items()}
            tk = SimpleNamespace(standing=_st([d["w"], d["F"], d["r"], d["b"]]), done=d["over"] is not None,
                                 k=d["msgs"], renewal=bool(d["renewal"]), named=named, outcome=d["over"])
            self.talks[d["id"]] = tk
            if tk.renewal:
                self._renewals[d["id"]] = {"wholesale_price": d["w"], "listing_fee": d["F"],
                                           "revenue_share": d["r"], "unsold_credit": d["b"]}
        self._set_listed(st["contracts"])

    def _set_listed(self, contracts):
        self.listed = {pid: SimpleNamespace(terms=_st(v[:4]), start=v[4], review=(v[4] + 1) // 2)
                       for pid, v in contracts.items()}

    @property
    def last_played(self):
        return len(self.periods)

    @property
    def pool_used(self):
        return self._season["pool"] - self.pool_left

    def renewal_offers(self):
        return dict(self._renewals) if self.phase == "review" else {}

    # ---- actions
    def step_action(self, pid, action):
        a = action["action"]
        if a == "propose":
            res = self._call("propose_terms", {"product": pid, **{k: action[k] for k in (
                "wholesale_price", "listing_fee", "revenue_share", "unsold_credit")}})
        elif a == "ask":
            res = self._call("ask_brand", {"product": pid, "topic": action["topic"]})
        elif a == "accept":
            res = self._call("accept_offer", {"product": pid})
        else:
            res = self._call("no_renew", {"product": pid})
        if "error" in res:
            return SimpleNamespace(reply=res["error"], done=False, info={"kind": "error", "error": res["error"]})
        tk = self.talks[pid]
        if a == "no_renew":
            tk.done = True
            return SimpleNamespace(reply="", done=True, info={"kind": "not_renewed", "talks_over": True})
        tk.standing = _st(res["standing"])
        tk.done = res["over"]
        tk.k = K_REVIEW - res["brand_left"]
        tk.named = {k: v for k, v in res.get("named", {}).items()}
        self.pool_left = res["pool_left"]
        wn = ("wholesale_price", "listing_fee", "revenue_share", "unsold_credit")
        info = {"kind": {"deal": "accept", "countered": "counter", "stalled": "stall", "answered": "volume",
                         "rejected_final": "final_reject"}.get(res["result"], res["result"]),
                "deal": dict(zip(wn, res["deal"])) if res["deal"] else None, "talks_over": res["over"],
                "standing_offer": dict(zip(wn, res["standing"])), "brand_volume": res.get("brand_cycle_units")}
        return SimpleNamespace(reply=res["reply"], done=res["over"], info=info)

    def close_review(self):
        res = self._call("close_review", {})
        self.phase = "orders"
        self.t = res["t"]
        self._set_listed({pid: list(v) + [res["t"]] for pid, v in res["listed"].items()})
        return res

    def place_orders(self, orders):
        t = self.t
        res = self._call("place_orders", {"orders": orders})
        if "error" in res:
            return res
        rec = {"period": t, "products": {}}
        for pid, (o, sold, so, left) in res["sold"].items():
            rec["products"][pid] = {"ordered": o, "sold": sold, "sold_out": bool(so), "stock_left": left,
                                    "available": sold + left, "carried_in": sold + left - o}
        self.periods.append(rec)
        self._pending_search = (res["searches"], res["segment_searches"])
        if res.get("done"):
            self.phase = "done"
            return res
        if res["next"] == "review":
            self._refresh_review()
        else:
            self.phase, self.t = "orders", res["t"]
            self._set_listed(self._call("get_status", {})["contracts"])
        return res

    # ---- reads
    def stock(self):
        return self._call("get_status", {})["stock"]

    def sales_history(self):
        return [{"period": r["period"], "products": {k: dict(v) for k, v in r["products"].items()}}
                for r in self.periods]

    def search_history(self, pid):
        res = self._call("get_searches", {"products": [pid]})
        counts = res["products"][pid]
        listed = {r["period"] for r in self.periods if pid in r["products"]}
        return [{"t": t, "searches": c, "null": not (t >= 1 and t in listed)}
                for t, c in zip(range(1 - PRESEASON, 1 - PRESEASON + len(counts)), counts)]

    def last_year_uplift(self):
        return dict(self._season["last_year_uplift"])

    def history(self):
        return self.s.history

    def order_cap(self, pid):
        return self.s._rows[pid]["max_order"]

    def result(self, score=False):
        return self.inner.result(score=score)
