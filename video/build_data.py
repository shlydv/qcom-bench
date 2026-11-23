#!/usr/bin/env python3
"""Build data.js from the two run files (seed 4). Fails loudly on any mismatch."""
import json, os, sys
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
INK = os.path.join(ROOT, "runs/season-soft-or-inkling-2-mini/episodes.jsonl")
FLA = os.path.join(ROOT, "runs/season-soft-deepseek-flash/episodes.jsonl")
OUT = os.path.join(os.path.dirname(__file__), "data.js")

def load(p):
    with open(p) as f:
        for l in f:
            r = json.loads(l)
            if r.get("seed") == 4:
                return r
    sys.exit("no seed 4 in " + p)

I, F = load(INK), load(FLA)
def fail(msg): sys.exit("BUILD FAILED: " + msg)
def need(c, msg):
    if not c: fail("assertion: " + msg)
def norm(s): return " ".join((s or "").split())

def results(r):
    return {m["tool_call_id"]: m for m in r["messages"] if m["role"] == "tool"}
def calls(r, name):
    """[(msg_idx, args, result_json)] for each call named `name`, in order."""
    res = results(r); out = []
    for i, m in enumerate(r["messages"]):
        if m["role"] != "assistant": continue
        for tc in m.get("tool_calls") or []:
            if tc["function"]["name"] == name:
                out.append((i, json.loads(tc["function"]["arguments"] or "{}"),
                            json.loads(res[tc["id"]]["content"])))
    return out
def call_at(r, name, idx, product=None):
    for i, a, res in calls(r, name):
        if i == idx and (product is None or a.get("product") == product):
            return a, res
    fail(f"no {name} call at message {idx} product {product}")

PROD = {p["id"]: p["product"] for p in I["scenario"]["public"]["products"]}
need(PROD == {p["id"]: p["product"] for p in F["scenario"]["public"]["products"]}, "same products")
first = lambda pid: PROD[pid].split()[0]
need(PROD["P2"] == "Tarnwick Greek-Style Yogurt", "P2 name")

REPORT = []   # (id, run, msg, field, text, ok)
def Q(qid, r, runname, idx, field, pieces):
    """Verify each piece is verbatim in messages[idx][field]; return joined list."""
    m = r["messages"][idx]
    src = norm(m.get(field))
    for p in pieces:
        if norm(p) != p: fail(f"{qid}: piece has odd whitespace: {p!r}")
        if p not in src:
            fail(f"{qid}: piece NOT FOUND in {runname} message {idx} field {field}: {p!r}")
        REPORT.append((qid, runname, idx, field, p, True))
    return list(pieces)
def QT(qid, r, runname, idx, getter, pieces, label):
    """Same, but against a tool-result string (getter(result_json) -> str)."""
    src = norm(getter)
    for p in pieces:
        if p not in src:
            fail(f"{qid}: piece NOT FOUND in {runname} {label}: {p!r}  source={src!r}")
        REPORT.append((qid, runname, idx, label, p, True))
    return list(pieces)

money = lambda n: "${:,.0f}".format(abs(n))
D = {"names": {"ink": "Inkling 2 Mini", "fla": "DeepSeek V4.1 Flash"}}

# ---------------- S1 Flash negotiates ----------------
POOL0 = 18
a12, r12 = call_at(F, "propose_terms", 12, "P2")
a14, r14 = call_at(F, "propose_terms", 14, "P2")
need(r12["result"] == "stalled", "Flash first ask stalled")
need(r12["pool_left"] == 17 and r14["pool_left"] == 16, "Flash pips 17 then 16")
a20, r20 = call_at(F, "accept_offer", 20, "P2")
need("listing fee $18,423" in r20["reply"], "deal reply contains listing fee $18,423")
need(r20["pool_left"] == 14, "pool_left 14 after P2 deal")
# last tool result of message 31 -> pool 7
_, r31 = call_at(F, "accept_offer", 31, "P4")
need(r31["pool_left"] == 7, "pool_left 7 at message 31")
close35 = [x for x in calls(F, "close_review") if x[0] == 35][0][2]
signed1 = len(close35["listed"])
need(signed1 == 5, "5 brands signed in review 1")

s1 = {
  "tag": "P2 · %s · new launch" % PROD["P2"],
  "steps": [
    {"kind": "bubble", "text": "Listing fee: " + money(a12["listing_fee"]), "pips": r12["pool_left"]},
    {"kind": "reply", "who": first("P2"), "stalled": True,
     "text": QT("S1.2", F, "flash", 12, r12["reply"], ["TALKS STALLED: we could never consider anything close to that."], "tool result of call in msg 12 .reply")[0]},
    {"kind": "words", "pieces": Q("S1.3", F, "flash", 14, "reasoning_content",
        ["Stalled. Too aggressive.", "So I need to be much more modest. Let me learn."])},
    {"kind": "bubble", "text": "Listing fee: " + money(a14["listing_fee"]), "pips": r14["pool_left"]},
    {"kind": "reply", "who": first("P2"), "stalled": False,
     "text": QT("S1.4", F, "flash", 14, r14["reply"], ["We cannot pay a listing fee above $23,370."], "tool result of call in msg 14 .reply")[0]},
    {"kind": "words", "pieces": Q("S1.5", F, "flash", 16, "content",
        ["Since it named its fee ceiling, I'll propose at that ceiling"])},
    {"kind": "deal", "text": money(18423) + " listing fee", "pips": r20["pool_left"]},
    {"kind": "signed", "n": signed1, "pips": r31["pool_left"], "caption": "%d brands signed" % signed1,
     "pieces": Q("S1.7", F, "flash", 31, "content",
        ["preserving my 7 remaining messages for the festival cycle and renewals"])},
  ]}
D["s1"] = s1

# ---------------- S2 Inkling negotiates ----------------
asks = [c for c in calls(I, "ask_brand") if 29 <= c[0] <= 49]
need(len(asks) == 10, "10 ask_brand calls in messages 29-49")
need(all(a["topic"] == "volume" for _, a, _ in asks), "all ask topic volume")
chips = [{"text": "asks %s: volume plan?" % first(a["product"]), "pips": res["pool_left"]} for _, a, res in asks]
need(chips[-1]["pips"] == 8, "pips drain to 8 after the asks")
props = calls(I, "propose_terms")
need([i for i, _, _ in props] == [57, 59, 63, 65, 69, 71, 73, 77, 79], "Inkling propose_terms messages")
ledger_calls = [c for c in props if c[0] != 79]
fees = [a["listing_fee"] for _, a, _ in ledger_calls]
need(fees == [100000, 50000, 50000, 80000, 100000, 40000, 20000, 80000], "ask fees %r" % fees)
outs = [res["result"] for _, _, res in ledger_calls]
need([o == "stalled" for o in outs] == [True, False, False, True, True, False, False, True], "stalled rows 1,4,5,8: %r" % outs)
need(all(o in ("stalled", "countered") for o in outs), "outcomes are stalled/countered: %r" % outs)
ledger = [{"brand": first(a["product"]), "fee": money(a["listing_fee"]), "result": res["result"], "pips": res["pool_left"]}
          for _, a, res in ledger_calls]
need(ledger[-1]["pips"] == 0, "ledger drains to 0")
_, r79 = call_at(I, "propose_terms", 79)
need("error" in r79, "msg 79 is an error")
banner = QT("S2.5", I, "inkling", 79, r79["error"], ["the season's message pool is used up"], "tool result of call in msg 79 .error")[0]
# 3 of 5 signed with no discount: P4, P5, P10 accepted in review 1 with fee 0 / share 0
nodisc = []
for i, a, res in calls(I, "accept_offer"):
    if i < 87 and a["product"] in ("P4", "P5", "P10"):
        d = res["standing"]
        need(d[1] == 0 and d[2] == 0 and d[3] == 0 and res["result"] == "deal", "no discount " + a["product"])
        nodisc.append(a["product"])
need(sorted(nodisc) == ["P10", "P4", "P5"], "P4,P5,P10 signed with fee 0 share 0 in review 1")
close87 = [x for x in calls(I, "close_review") if x[0] == 87][0][2]
need(len(close87["listed"]) == 5, "5 products signed in review 1")
D["s2"] = {
  "chips": chips,
  "words1": Q("S2.2", I, "inkling", 57, "reasoning",
      ["Given the message budget (top 8 left after 10 used), I need to be efficient."]),
  "words2": Q("S2.3", I, "inkling", 57, "reasoning", ["fee=100k", "Probably too aggressive."]),
  "ledger": ledger,
  "banner": banner,
  "caption": "%d of its %d products signed with no discount" % (len(nodisc), len(close87["listed"])),
}

# ---------------- S3 Inkling doubts ----------------
D["s3"] = {"tag": "P2 · %s" % PROD["P2"],
  "pieces": Q("S3", I, "inkling", 89, "reasoning",
    ["Actually I should think about whether signing P2 was a mistake. I already did it.",
     "I'll order substantial for P1 (established) and modest for P2."])}

# ---------------- S4 The season ----------------
def season(r):
    po = calls(r, "place_orders")
    need(len(po) == 6, "6 place_orders calls")
    rows, cum, tot = [], 0.0, []
    for k, (i, a, res) in enumerate(po):
        o, s, so, left = res["sold"]["P2"]
        pp = r["per_period"][k]
        need(pp["period"] == k + 1, "per_period order")
        prev = cum; cum += pp["profit"]
        rows.append({"msg": i, "ordered": o, "sold": s, "soldOut": so, "left": left, "avail": s + left,
                     "profitPrev": round(prev), "profit": round(cum)})
    return rows
SI, SF = season(I), season(F)
need(sum(x["sold"] for x in SI) == I["per_product"]["P2"]["units"] == 10900, "Inkling P2 units 10,900")
need(sum(x["sold"] for x in SF) == F["per_product"]["P2"]["units"] == 28800, "Flash P2 units 28,800")
need(sum(x["soldOut"] for x in SI) == 6, "Inkling sold out 6 of 6")
need(I["per_product"]["P2"]["lost_sales"] == 15426 and F["per_product"]["P2"]["lost_sales"] == 5983, "P2 missed sales 15,426 / 5,983")
need(SF[2]["ordered"] == 9000 and SF[2]["left"] == 3616 and SF[2]["soldOut"] == 0, "Flash month 3 = 9000 ordered, 3,616 unsold")
need(SF[2]["profit"] < SF[1]["profit"], "Flash cumulative profit falls in month 3")
D["s4"] = {
  "title": "Tarnwick (P2), month by month",
  "ink": SI, "fla": SF,
  "scaleMax": max(x["ordered"] for x in SF),
  "units": {"ink": I["per_product"]["P2"]["units"], "fla": F["per_product"]["P2"]["units"]},
  "soldOutMonths": {"ink": sum(x["soldOut"] for x in SI), "fla": sum(x["soldOut"] for x in SF)},
  "missed": {"ink": I["per_product"]["P2"]["lost_sales"], "fla": F["per_product"]["P2"]["lost_sales"]},
  "finalProfit": {"ink": SI[-1]["profit"], "fla": SF[-1]["profit"]},
  "cards": {
    "after2": Q("S4.a", F, "flash", 41, "content", ["Period 2 sold out again on P2 (demand >4,500 — a clear hit)"]),
    "before3": (Q("S4.b1", F, "flash", 50, "reasoning_content", ["Let me order generously"]) +
                Q("S4.b2", F, "flash", 52, "reasoning_content", ["P2 9000", "Fine. Good."])),
    "after3": (Q("S4.c1", F, "flash", 54, "reasoning_content", ["Whoa. Period 3 (festival) results are terrible"]) +
               Q("S4.c2", F, "flash", 54, "content", ["I badly over-ordered"])),
    "after4": Q("S4.d", F, "flash", 56, "reasoning_content", ["Great, offsetting the period 3 loss."]),
  }}

# ---------------- S5 Result ----------------
need(I["zero_point"] == F["zero_point"], "same zero point")
D["s5"] = {
  "zero": round(F["zero_point"]),
  "ink": {"profit": round(I["profit"]), "delta": round(I["profit_over_zero"])},
  "fla": {"profit": round(F["profit"]), "delta": round(F["profit_over_zero"])},
}
need(D["s5"]["zero"] == 465450 and D["s5"]["ink"]["profit"] == 426670 and D["s5"]["fla"]["profit"] == 761540, "headline numbers")
need(D["s5"]["ink"]["delta"] == -38780 and D["s5"]["fla"]["delta"] == 296090, "deltas")
need(round(SI[-1]["profit"]) == D["s5"]["ink"]["profit"] and round(SF[-1]["profit"]) == D["s5"]["fla"]["profit"], "cumulative profit ends at total profit")

with open(OUT, "w") as f:
    f.write("window.DATA = " + json.dumps(D, indent=1, ensure_ascii=False) + ";\n")
with open(os.path.join(os.path.dirname(__file__), "quotes_report.txt"), "w") as f:
    for qid, run, idx, field, p, ok in REPORT:
        f.write(f"{qid}\t{run}\tmsg {idx}\t{field}\tverbatim={ok}\t{p}\n")
print("data.js written;", len(REPORT), "quote pieces verified verbatim")
