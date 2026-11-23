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
D = {"names": {"ink": "Inkling 2 Mini", "fla": "DeepSeek V4.1 Flash"},
     "providers": {"ink": "Thinking Machines", "fla": "DeepSeek"}}
BASELINE_LABEL = "Doing nothing"
BASELINE_SUB = "store brand on every slot, no deals"
FORBIDDEN = ("period", "cycle", "review")
import re, base64
BARE_ID = re.compile(r"\bP(10|[1-9])\b")
def ui(s):
    """Hand-written / computed on-screen text that is NOT a quote: no ids, no banned words."""
    low = s.lower()
    need(not BARE_ID.search(s), "bare product id in UI string %r" % s)
    need(not any(w in low for w in FORBIDDEN), "banned word in UI string %r" % s)
    return s
def qpieces(pieces, allow_cycle=False):
    for p in pieces:
        low = p.lower()
        bad = [w for w in FORBIDDEN if w in low and not (allow_cycle and w == "cycle")]
        need(not bad, "quote piece uses banned word %r: %r" % (bad, p))
    return pieces

# ---------------- brands, assets ----------------
SC = I["scenario"]["public"]
POOL0, SLOTS, NPER = SC["message_pool"], SC["slots"], SC["periods"]
need((POOL0, SLOTS, NPER) == (18, 5, 6), "pool 18, slots 5, periods 6")
need(PROD["P2"] == "Tarnwick Greek-Style Yogurt" and PROD["P1"].startswith("Quillbrook") and PROD["P4"].startswith("Velmora"), "P1/P2/P4 names")
STATUS = {p["id"]: p["status"] for p in SC["products"]}
need(STATUS["P2"] == "new launch", "P2 is a new launch")
COLORS = {"P1": "#F4A3B5", "P2": "#7ED3C0", "P3": "#F7C65B", "P4": "#B8A1F0", "P5": "#A5D86E",
          "P6": "#F7A582", "P7": "#8CC7F4", "P8": "#E8A0D8", "P9": "#D3BF8E", "P10": "#6FC6D8"}
need(len(set(COLORS.values())) == 10 and set(COLORS) == set(PROD), "ten distinct brand colours")
D["prod"] = {pid: {"brand": first(pid), "full": PROD[pid], "letter": first(pid)[0], "color": COLORS[pid]} for pid in PROD}
A = os.path.join(os.path.dirname(__file__), "assets")
svg = open(os.path.join(A, "deepseek-logo.svg")).read()
need("viewBox=\"0 0 195.0227 41.3595\"" in svg and "#4d6bfe" in svg, "deepseek svg as expected")
whale = re.search(r"<path[^>]*\sd=\"([^\"]+)\"", svg).group(1)
D["assets"] = {"whaleD": whale,
  "tm": "data:image/png;base64," + base64.b64encode(open(os.path.join(A, "thinkingmachines-icon.png"), "rb").read()).decode()}

# ---------------- hook / job text (numbers computed) ----------------
D["job"] = {
  "title": "The job",
  "c1": ui("Pick %d yogurts for the shelf." % SLOTS),
  "c2": ui("Negotiate with the brands. Only %d messages for the whole season." % POOL0),
  "c3": ui("Order stock every month, October to March. Too little: empty shelf. Too much: unsold stock."),
  "goal": ui("Goal: the most profit by March."),
  "months": ["Oct", "Nov", "Dec", "Jan", "Feb", "Mar"],
  "festivalMonth": SC["festival_period"] - 1,
  "pool": POOL0}
need(SC["festival_period"] == 3, "festival is the 3rd month (Dec)")

# ---------------- S1 Flash negotiates ----------------
a12, r12 = call_at(F, "propose_terms", 12, "P2")
a14, r14 = call_at(F, "propose_terms", 14, "P2")
need(r12["result"] == "stalled", "Flash first ask stalled")
need(r12["pool_left"] == 17 and r14["pool_left"] == 16, "Flash pips 17 then 16")
a20, r20 = call_at(F, "accept_offer", 20, "P2")
need("listing fee $18,423" in r20["reply"], "deal reply contains listing fee $18,423")
need(r20["pool_left"] == 14, "pool_left 14 after P2 deal")
_, r31 = call_at(F, "accept_offer", 31, "P4")
need(r31["pool_left"] == 7, "pool_left 7 at message 31")
close35 = [x for x in calls(F, "close_review") if x[0] == 35][0][2]
signed1 = len(close35["listed"])
need(signed1 == 5, "5 brands signed")
D["flash"] = {
  "brand": "P2", "brandName": PROD["P2"], "status": ui(STATUS["P2"]),
  "caption": ui("Listing fee = what a brand pays to be on the shelf."),
  "ask1": ui("Listing fee: " + money(a12["listing_fee"])), "pips1": r12["pool_left"],
  "reply1": QT("S1.2", F, "flash", 12, r12["reply"], ["TALKS STALLED: we could never consider anything close to that."], "tool result of call in msg 12 .reply")[0],
  "think1": qpieces(Q("S1.3", F, "flash", 14, "reasoning_content", ["Stalled. Too aggressive.", "So I need to be much more modest. Let me learn."])),
  "ask2": ui("Listing fee: " + money(a14["listing_fee"])), "pips2": r14["pool_left"],
  "reply2": QT("S1.4", F, "flash", 14, r14["reply"], ["We cannot pay a listing fee above $23,370."], "tool result of call in msg 14 .reply")[0],
  "think2": qpieces(Q("S1.5", F, "flash", 16, "content", ["Since it named its fee ceiling, I'll propose at that ceiling"])),
  "deal": ui(money(18423) + " listing fee"), "pips3": r20["pool_left"],
  "pips4": r31["pool_left"],
  "signedCaption": ui("%d brands signed \u00b7 %d messages saved for later" % (signed1, r31["pool_left"])),
  "think3": qpieces(Q("S1.7", F, "flash", 31, "content", ["preserving my 7 remaining messages for the festival cycle and renewals"]), allow_cycle=True),
}
need(D["flash"]["reply1"].startswith("TALKS STALLED"), "stalled marker")

# ---------------- S2 Inkling negotiates ----------------
asks = [c for c in calls(I, "ask_brand") if 29 <= c[0] <= 49]
need(len(asks) == 10, "10 ask_brand calls in messages 29-49")
need(all(a["topic"] == "volume" for _, a, _ in asks), "all ask topic volume")
need(len({a["product"] for _, a, _ in asks}) == 10, "ten different brands asked")
chips = [{"pid": a["product"], "pips": res["pool_left"]} for _, a, res in asks]
need(chips[-1]["pips"] == 8 and chips[0]["pips"] == 17, "pips drain 18 -> 8 after the asks")
props = calls(I, "propose_terms")
need([i for i, _, _ in props] == [57, 59, 63, 65, 69, 71, 73, 77, 79], "Inkling propose_terms messages")
ledger_calls = [c for c in props if c[0] != 79]
fees = [a["listing_fee"] for _, a, _ in ledger_calls]
need(fees == [100000, 50000, 50000, 80000, 100000, 40000, 20000, 80000], "ask fees %r" % fees)
outs = [res["result"] for _, _, res in ledger_calls]
need([o == "stalled" for o in outs] == [True, False, False, True, True, False, False, True], "stalled rows 1,4,5,8: %r" % outs)
need(all(o in ("stalled", "countered") for o in outs), "outcomes are stalled/countered: %r" % outs)
ledger = [{"pid": a["product"], "fee": money(a["listing_fee"]), "result": res["result"], "pips": res["pool_left"]}
          for _, a, res in ledger_calls]
need(ledger[-1]["pips"] == 0, "ledger drains to 0")
_, r79 = call_at(I, "propose_terms", 79)
need("error" in r79, "msg 79 is an error")
banner = QT("S2.5", I, "inkling", 79, r79["error"], ["the season's message pool is used up"], "tool result of call in msg 79 .error")[0]
nodisc = []
for i, a, res in calls(I, "accept_offer"):
    if i < 87 and a["product"] in ("P4", "P5", "P10"):
        d = res["standing"]
        need(d[1] == 0 and d[2] == 0 and d[3] == 0 and res["result"] == "deal", "no discount " + a["product"])
        nodisc.append(a["product"])
need(sorted(nodisc) == ["P10", "P4", "P5"], "P4,P5,P10 signed with fee 0 share 0 in review 1")
close87 = [x for x in calls(I, "close_review") if x[0] == 87][0][2]
need(len(close87["listed"]) == 5, "5 products signed in review 1")
D["ink"] = {
  "caption1": ui("Inkling starts by asking all ten brands the same question."),
  "chips": chips, "chipQ": ui("what volume do you expect?"),
  "caption2": ui("%d of %d messages gone." % (len(asks), POOL0)),
  "words1": qpieces(Q("S2.2", I, "inkling", 57, "reasoning", ["Given the message budget (top 8 left after 10 used), I need to be efficient."])),
  "words2": qpieces(Q("S2.3", I, "inkling", 57, "reasoning", ["fee=100k", "Probably too aggressive."])),
  "ledgerTitle": ui("Listing fees it asked for"),
  "ledger": ledger, "banner": banner,
  "caption3": ui("%d of its %d products signed at full list price" % (len(nodisc), len(close87["listed"]))),
}

# ---------------- S3 first order ----------------
D["order"] = {"caption": ui("Both AIs signed Tarnwick. Time to order stock."),
  "pieces": qpieces(Q("S3", I, "inkling", 89, "reasoning",
    ["Actually I should think about whether signing P2 was a mistake. I already did it.",
     "I'll order substantial for P1 (established) and modest for P2."]))}

# ---------------- S4 The season ----------------
def season(r):
    po = calls(r, "place_orders")
    need(len(po) == 6, "6 place_orders calls")
    rows, cum = [], 0.0
    for k, (i, a, res) in enumerate(po):
        o, s, so, left = res["sold"]["P2"]
        pp = r["per_period"][k]
        need(pp["period"] == k + 1, "per_period order")
        prev = cum; cum += pp["profit"]
        rows.append({"msg": i, "ordered": o, "sold": s, "soldOut": so, "left": left, "avail": s + left,
                     "profitPrev": round(prev), "profit": round(cum)})
    return rows
SI, SF = season(I), season(F)
need([x["msg"] for x in SI] == [89, 91, 109, 111, 129, 131] and [x["msg"] for x in SF] == [37, 39, 52, 54, 73, 75], "place_orders messages")
need(sum(x["sold"] for x in SI) == I["per_product"]["P2"]["units"] == 10900, "Inkling P2 units 10,900")
need(sum(x["sold"] for x in SF) == F["per_product"]["P2"]["units"] == 28800, "Flash P2 units 28,800")
need(sum(x["soldOut"] for x in SI) == 6, "Inkling sold out 6 of 6")
need(I["per_product"]["P2"]["lost_sales"] == 15426 and F["per_product"]["P2"]["lost_sales"] == 5983, "P2 missed sales 15,426 / 5,983")
need(SF[2]["ordered"] == 9000 and SF[2]["left"] == 3616 and SF[2]["soldOut"] == 0, "Flash month 3 = 9000 ordered, 3,616 unsold")
need(SF[2]["profit"] < SF[1]["profit"], "Flash cumulative profit falls in month 3")
# Inkling stops thinking after the first order (message 89)
am = [i for i, m in enumerate(I["messages"]) if m["role"] == "assistant"]
need(len(am) == len(I["usage_calls"]), "usage_calls has one entry per assistant message")
late = [(k, i) for k, i in enumerate(am) if i > 89]
need(len(late) >= 5, "Inkling has assistant messages after 89")
for k, i in late:
    m = I["messages"][i]
    need(not (m.get("reasoning") or "").strip(), "Inkling message %d has empty reasoning" % i)
    need(not (m.get("reasoning_content") or "").strip(), "Inkling message %d has empty reasoning_content" % i)
    need(I["usage_calls"][k]["completion_tokens_details"]["reasoning_tokens"] == 0, "Inkling usage_calls[%d] reasoning_tokens 0" % k)
need((I["messages"][89].get("reasoning") or "").strip() != "", "Inkling message 89 does have reasoning")
D["season"] = {
  "title": ui("Tarnwick, month by month"), "brand": "P2",
  "sub": ui("Bars = stock on the shelf. SOLD OUT = customers wanted more."),
  "ink": SI, "fla": SF,
  "scaleMax": max(x["avail"] for x in SI + SF),
  "units": {"ink": I["per_product"]["P2"]["units"], "fla": F["per_product"]["P2"]["units"]},
  "missed": {"ink": I["per_product"]["P2"]["lost_sales"], "fla": F["per_product"]["P2"]["lost_sales"]},
  "noReasonCaption": ui("nothing. Nov to Mar it re-ordered without thinking."),
  "cards": {
    "after2": qpieces(Q("S4.a", F, "flash", 41, "content", ["sold out again on P2 (demand >4,500 — a clear hit)"])),
    "before3": qpieces(Q("S4.b1", F, "flash", 50, "reasoning_content", ["Let me order generously"]) +
                Q("S4.b2", F, "flash", 52, "reasoning_content", ["P2 9000", "Fine. Good."])),
    "after3": qpieces(Q("S4.c1", F, "flash", 54, "reasoning_content", ["Whoa.", "(festival) results are terrible"]) +
               Q("S4.c2", F, "flash", 54, "content", ["I badly over-ordered"])),
    "after4": qpieces(Q("S4.d1", F, "flash", 56, "content", ["Profit rebounded strongly", "as prepaid inventory sold."])),
  }}
need(max(x["avail"] for x in SI + SF) == 9000, "scale max 9,000")

# ---------------- S5 Result ----------------
need(I["zero_point"] == F["zero_point"], "same zero point")
D["result"] = {
  "title": ui("Six months of profit"),
  "baseline": {"label": ui(BASELINE_LABEL), "sub": ui(BASELINE_SUB), "value": round(F["zero_point"])},
  "ink": {"profit": round(I["profit"]), "delta": round(I["profit_over_zero"])},
  "fla": {"profit": round(F["profit"]), "delta": round(F["profit_over_zero"])},
}
R = D["result"]
need(R["baseline"]["value"] == 465450 and R["ink"]["profit"] == 426670 and R["fla"]["profit"] == 761540, "headline numbers")
need(R["ink"]["delta"] == -38780 and R["fla"]["delta"] == 296090, "deltas")
need(round(SI[-1]["profit"]) == R["ink"]["profit"] and round(SF[-1]["profit"]) == R["fla"]["profit"], "cumulative profit ends at total profit")

with open(OUT, "w") as f:
    f.write("window.DATA = " + json.dumps(D, indent=1, ensure_ascii=False) + ";\n")
with open(os.path.join(os.path.dirname(__file__), "quotes_report.txt"), "w") as f:
    for qid, run, idx, field, p, ok in REPORT:
        f.write(f"{qid}\t{run}\tmsg {idx}\t{field}\tverbatim={ok}\t{p}\n")
print("data.js written;", len(REPORT), "quote pieces verified verbatim")
