#!/usr/bin/env python3
"""Build standalone, zero-CDN, light-theme editorial HTML report for QCom-Bench v2.

Reads ONLY:
  - docs/qcom-bench-v2/benchmark_data.json
  - docs/qcom-bench-v0.json            (optional historical v0 LLM reference)
  - docs/walk-away/numbers.json        (optional historical v1 walk-away reference)

Writes:
  - docs/qcom-bench-v2/index.html
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA = ROOT / "docs" / "qcom-bench-v2" / "benchmark_data.json"
DEFAULT_OUT = ROOT / "docs" / "qcom-bench-v2" / "index.html"
V0_PATH = ROOT / "docs" / "qcom-bench-v0.json"
V1_WALK_PATH = ROOT / "docs" / "walk-away" / "numbers.json"

HTML_TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>QCom-Bench v2 — 4-Pillar Quick-Commerce &amp; Continual World-Model Benchmark</title>
<style>
  :root {
    --bg: #faf9f6;
    --surface: #ffffff;
    --surface-2: #f4f3ef;
    --ink: #18181b;
    --muted: #52525b;
    --faint: #71717a;
    --border: #e4e4e7;
    --border-strong: #d4d4d8;
    --wm: #0f766e;
    --wm-soft: #ccfbf1;
    --exp: #c2410c;
    --exp-soft: #ffedd5;
    --stat: #64748b;
    --heur: #1d4ed8;
    --shock: #d97706;
    --pass: #15803d;
    --pass-bg: #dcfce7;
    --adv: #b91c1c;
    --adv-bg: #fee2e2;
    --serif: Georgia, "Iowan Old Style", "Palatino Linotype", serif;
    --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    background: var(--bg);
    color: var(--ink);
    font-family: var(--sans);
    font-size: 14px;
    line-height: 1.55;
    -webkit-font-smoothing: antialiased;
  }
  header {
    background: var(--surface);
    border-bottom: 1px solid var(--border);
    padding: 28px 32px 0;
  }
  .wrap { max-width: 1180px; margin: 0 auto; }
  .eyebrow {
    font-family: var(--mono);
    font-size: 11px;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: var(--wm);
    font-weight: 600;
  }
  h1 {
    font-family: var(--serif);
    font-size: 32px;
    font-weight: 600;
    margin: 6px 0 8px;
    letter-spacing: -0.02em;
    color: var(--ink);
  }
  .subtitle {
    color: var(--muted);
    font-size: 15px;
    max-width: 820px;
    margin: 0 0 20px;
  }
  nav.tabs {
    display: flex;
    gap: 6px;
    flex-wrap: wrap;
    border-top: 1px solid var(--border);
    padding-top: 0;
    margin-top: 8px;
  }
  nav.tabs button {
    appearance: none;
    border: none;
    background: transparent;
    padding: 12px 16px;
    font-family: var(--sans);
    font-size: 13px;
    font-weight: 500;
    color: var(--muted);
    cursor: pointer;
    border-bottom: 2px solid transparent;
    transition: color 0.15s, border-color 0.15s;
  }
  nav.tabs button:hover { color: var(--ink); }
  nav.tabs button.active {
    color: var(--wm);
    border-bottom-color: var(--wm);
    font-weight: 600;
  }
  main { padding: 28px 32px 64px; }
  .tab-panel { display: none; }
  .tab-panel.active { display: block; }
  .kpi-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
    gap: 14px;
    margin-bottom: 24px;
  }
  .kpi {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 16px 18px;
  }
  .kpi .label {
    font-family: var(--mono);
    font-size: 11px;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--faint);
  }
  .kpi .value {
    font-family: var(--serif);
    font-size: 28px;
    font-weight: 600;
    margin: 4px 0 2px;
    color: var(--ink);
  }
  .kpi .value.wm { color: var(--wm); }
  .kpi .sub { font-size: 12px; color: var(--muted); }
  .card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 20px 22px;
    margin-bottom: 20px;
  }
  .card h2 {
    font-family: var(--serif);
    font-size: 20px;
    font-weight: 600;
    margin: 0 0 4px;
  }
  .card h3 {
    font-family: var(--sans);
    font-size: 14px;
    font-weight: 600;
    margin: 14px 0 8px;
    color: var(--ink);
  }
  .card .desc { font-size: 13px; color: var(--muted); margin: 0 0 14px; }
  .two-col {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(460px, 1fr));
    gap: 18px;
  }
  .three-col {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
    gap: 16px;
  }
  table {
    width: 100%;
    border-collapse: collapse;
    font-size: 13px;
  }
  th, td {
    text-align: left;
    padding: 7px 10px;
    border-bottom: 1px solid var(--border);
  }
  th {
    font-family: var(--mono);
    font-size: 11px;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--faint);
    background: var(--surface-2);
    font-weight: 600;
  }
  td.num, th.num { text-align: right; font-family: var(--mono); font-variant-numeric: tabular-nums; }
  tr.row-wm td { background: #f0fdfa; font-weight: 600; }
  tr.row-ref td { background: #f8fafc; color: var(--muted); }
  tr.row-adv td { color: var(--adv); }
  .badge {
    display: inline-block;
    padding: 2px 7px;
    border-radius: 999px;
    font-family: var(--mono);
    font-size: 10px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.04em;
  }
  .badge.pass { background: var(--pass-bg); color: var(--pass); }
  .badge.fail { background: var(--adv-bg); color: var(--adv); }
  .badge.wm { background: var(--wm-soft); color: var(--wm); }
  .badge.adv { background: var(--adv-bg); color: var(--adv); }
  .badge.comp { background: #dbeafe; color: #1d4ed8; }
  .badge.ref { background: #f1f5f9; color: #475569; }
  .pill-row { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 14px; }
  .pill-btn {
    border: 1px solid var(--border-strong);
    background: var(--surface);
    color: var(--muted);
    padding: 6px 12px;
    border-radius: 999px;
    font-size: 12px;
    font-weight: 500;
    cursor: pointer;
  }
  .pill-btn.active {
    background: var(--wm);
    border-color: var(--wm);
    color: #ffffff;
  }
  .legend {
    display: flex;
    gap: 16px;
    flex-wrap: wrap;
    font-size: 12px;
    color: var(--muted);
    margin: 6px 0 10px;
  }
  .legend span { display: inline-flex; align-items: center; gap: 6px; }
  .swatch { width: 12px; height: 12px; border-radius: 3px; display: inline-block; }
  svg { width: 100%; height: auto; display: block; }
  .note {
    font-size: 12px;
    color: var(--muted);
    background: var(--surface-2);
    border-left: 3px solid var(--border-strong);
    padding: 10px 14px;
    border-radius: 0 6px 6px 0;
    margin-top: 12px;
  }
  .slider-bar {
    display: flex;
    align-items: center;
    gap: 12px;
    margin: 10px 0 14px;
    padding: 10px 14px;
    background: var(--surface-2);
    border-radius: 8px;
  }
  .slider-bar input[type=range] { flex: 1; accent-color: var(--wm); }
  .mono { font-family: var(--mono); }
  footer {
    max-width: 1180px;
    margin: 0 auto;
    padding: 18px 32px 36px;
    border-top: 1px solid var(--border);
    color: var(--faint);
    font-size: 12px;
  }
</style>
</head>
<body>
<header>
  <div class="wrap">
    <div class="eyebrow">QCom-Bench v2 &middot; Deterministic Multi-Pillar Quick-Commerce Suite</div>
    <h1>Operational Benchmarks &amp; Compressive Symbolic World Models</h1>
    <p class="subtitle">
      Six zero-dependency RL environments across four quick-commerce pillars (Negotiation, Assortment &amp; Renewals,
      Demand &amp; Dynamic Pricing, Dark-Store Warehouse &amp; FEFO), strictly public-observation world-model agents,
      and continual-learning drift evaluation with bayesian changepoint forgetting.
    </p>
    <nav class="tabs" id="tabs">
      <button class="active" data-tab="overview">1. Overview &amp; Composite</button>
      <button data-tab="pillars">2. 4 Pillars &amp; Anti-Gaming</button>
      <button data-tab="worldmodel">3. World Model &amp; Ablations</button>
      <button data-tab="continual">4. Continual Learning</button>
      <button data-tab="traces">5. Episode Trace Inspector</button>
    </nav>
  </div>
</header>

<main>
  <div class="wrap">
    <section class="tab-panel active" id="tab-overview"></section>
    <section class="tab-panel" id="tab-pillars"></section>
    <section class="tab-panel" id="tab-worldmodel"></section>
    <section class="tab-panel" id="tab-continual"></section>
    <section class="tab-panel" id="tab-traces"></section>
  </div>
</main>

<footer>
  Generated offline from <code>docs/qcom-bench-v2/benchmark_data.json</code> (plus historical v0/v1 reference JSONs).
  Zero external CDN dependencies. All scores on strictly held-out seeds.
</footer>

<script>
const DATA = __PAYLOAD_JSON__;

const SVG_NS = "http://www.w3.org/2000/svg";
function el(tag, attrs = {}, parent = null, text = null) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") n.className = v;
    else if (k === "html") n.innerHTML = v;
    else n.setAttribute(k, v);
  }
  if (text !== null) n.textContent = text;
  if (parent) parent.appendChild(n);
  return n;
}
function sEl(tag, attrs = {}, parent = null, text = null) {
  const n = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  if (text !== null) n.textContent = text;
  if (parent) parent.appendChild(n);
  return n;
}
function fmt(x, d = 3) {
  if (x === null || x === undefined || Number.isNaN(x)) return "—";
  return (x >= 0 ? "+" : "") + Number(x).toFixed(d);
}
function fmtPlain(x, d = 3) {
  if (x === null || x === undefined || Number.isNaN(x)) return "—";
  return Number(x).toFixed(d);
}
function fmtMoney(x) {
  if (x === null || x === undefined || Number.isNaN(x)) return "—";
  const sign = x < 0 ? "-" : "";
  return sign + "$" + Math.abs(Math.round(x)).toLocaleString();
}
function fmtBytes(b) {
  if (b >= 1024) return (b / 1024).toFixed(1) + " KB";
  return b + " B";
}

const bdata = DATA.bench;
const envs = bdata.envs;
const cont = bdata.continual;
const traces = bdata.traces;

// --- Tab switching ---
document.querySelectorAll("#tabs button").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("#tabs button").forEach(b => b.classList.remove("active"));
    document.querySelectorAll(".tab-panel").forEach(p => p.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById("tab-" + btn.dataset.tab).classList.add("active");
  });
});

// =============================================================================
// TAB 1: OVERVIEW & COMPOSITE
// =============================================================================
function renderOverview() {
  const root = document.getElementById("tab-overview");
  const comp = bdata.composite;
  const agCount = ["season", "demand", "warehouse"].filter(k => envs[k].anti_gaming_pass).length;
  const maxRatio = Math.max(...Object.values(cont).map(c => c.compression_ratio));
  const avgRatio = Object.values(cont).reduce((a, c) => a + c.compression_ratio, 0) / Object.keys(cont).length;

  const grid = el("div", { class: "kpi-grid" }, root);
  const kpis = [
    { label: "WM Composite (4 Pillars)", value: fmt(comp.symbolic_world_model_composite, 4), cls: "wm",
      sub: `Equal weight: styles, season, demand, warehouse` },
    { label: "Best Heuristic Composite", value: fmt(comp.best_heuristic_composite, 4), cls: "",
      sub: `Δ World Model vs Heuristic: ${fmt(comp.delta, 4)}` },
    { label: "Anti-Gaming Verification", value: `${agCount} / 3 PASS`, cls: "",
      sub: "Every exploit scores below weakest competent baseline" },
    { label: "Continual Compression", value: `${avgRatio.toFixed(1)}× avg`, cls: "wm",
      sub: `Up to ${maxRatio.toFixed(1)}× smaller than raw JSON history` },
    { label: "Held-Out Seed Range", value: `${bdata.seed_start}+`, cls: "",
      sub: "Never seen during calibration or agent design" },
  ];
  for (const k of kpis) {
    const c = el("div", { class: "kpi" }, grid);
    el("div", { class: "label" }, c, k.label);
    el("div", { class: "value " + k.cls }, c, k.value);
    el("div", { class: "sub" }, c, k.sub);
  }

  // Composite comparison bar chart (inline SVG with ±1 SE error bars)
  const card = el("div", { class: "card" }, root);
  el("h2", {}, card, "4-Pillar Leaderboard: Symbolic World Model vs Best Heuristic (±1 SE)");
  el("p", { class: "desc" }, card, "Normalized scores on held-out seeds (1.0 = perfect-information reference planner / oracle; 0.0 = static/do-nothing baseline).");
  const leg = el("div", { class: "legend" }, card);
  leg.innerHTML = `<span><i class="swatch" style="background:var(--heur)"></i>Best Public Heuristic</span>
                   <span><i class="swatch" style="background:var(--wm)"></i>Symbolic World Model (Public Only)</span>`;

  const svg = sEl("svg", { viewBox: "0 0 860 300" }, card);
  const items = comp.pillars.map(p => {
    const e = envs[p];
    const bh = e.best_heuristic;
    return {
      pillar: p,
      label: e.pillar,
      n: e.n,
      heurName: bh,
      h: e.players[bh],
      w: e.players.symbolic_world_model,
    };
  });
  const W = 860, H = 300, padL = 70, padR = 30, padT = 26, padB = 64;
  const chartW = W - padL - padR, chartH = H - padT - padB;
  const yMin = 0, yMax = 0.90;
  const yOf = v => padT + chartH * (1 - (v - yMin) / (yMax - yMin));
  for (let y = 0; y <= 0.9001; y += 0.15) {
    const yy = yOf(y);
    sEl("line", { x1: padL, x2: W - padR, y1: yy, y2: yy, stroke: "#e4e4e7", "stroke-width": 1 }, svg);
    sEl("text", { x: padL - 10, y: yy + 4, "text-anchor": "end", fill: "#71717a", "font-size": 11, "font-family": "var(--mono)" }, svg, y.toFixed(2));
  }
  const slotW = chartW / items.length;
  const barW = 46;
  items.forEach((it, idx) => {
    const cx = padL + slotW * (idx + 0.5);
    const xH = cx - barW - 6, xW = cx + 6;
    const drawBar = (x, st, color, tag) => {
      const yTop = yOf(Math.max(yMin, Math.min(yMax, st.mean)));
      const yBot = yOf(0);
      sEl("rect", { x, y: yTop, width: barW, height: Math.max(2, yBot - yTop), rx: 4, fill: color }, svg);
      // Error bar (±1 SE)
      const yLo = yOf(Math.max(yMin, st.mean - st.se));
      const yHi = yOf(Math.min(yMax, st.mean + st.se));
      sEl("line", { x1: x + barW / 2, x2: x + barW / 2, y1: yHi, y2: yLo, stroke: "#18181b", "stroke-width": 1.6 }, svg);
      sEl("line", { x1: x + barW / 2 - 6, x2: x + barW / 2 + 6, y1: yHi, y2: yHi, stroke: "#18181b", "stroke-width": 1.6 }, svg);
      sEl("line", { x1: x + barW / 2 - 6, x2: x + barW / 2 + 6, y1: yLo, y2: yLo, stroke: "#18181b", "stroke-width": 1.6 }, svg);
      sEl("text", { x: x + barW / 2, y: yHi - 7, "text-anchor": "middle", fill: "#18181b", "font-size": 11, "font-weight": 600, "font-family": "var(--mono)" }, svg, st.mean.toFixed(3));
    };
    drawBar(xH, it.h, "#1d4ed8", it.heurName);
    drawBar(xW, it.w, "#0f766e", "WM");
    const delta = it.w.mean - it.h.mean;
    sEl("text", { x: cx, y: H - padB + 20, "text-anchor": "middle", fill: "#18181b", "font-size": 12, "font-weight": 600 }, svg, it.pillar);
    sEl("text", { x: cx, y: H - padB + 35, "text-anchor": "middle", fill: "#52525b", "font-size": 10.5, "font-family": "var(--mono)" }, svg, `vs ${it.heurName} (Δ ${fmt(delta, 3)})`);
    sEl("text", { x: cx, y: H - padB + 49, "text-anchor": "middle", fill: "#71717a", "font-size": 10, "font-family": "var(--mono)" }, svg, `n=${it.n} held-out seeds`);
  });

  // Historical v0 / v1 LLM Reference context
  const refRow = el("div", { class: "two-col" }, root);
  if (DATA.v0 && DATA.v0.points) {
    const vc = el("div", { class: "card" }, refRow);
    el("h2", {}, vc, "Historical Reference: QCom-Bench v0 (one-deal LLMs)");
    el("p", { class: "desc" }, vc, "Preserved directly from docs/qcom-bench-v0.json (single-deal negotiation, no hidden styles).");
    const tbl = el("table", {}, vc);
    el("thead", {}, tbl).innerHTML = "<tr><th>Model</th><th>Family</th><th class='num'>Score</th><th class='num'>Cost / 100</th><th class='num'>Cases</th></tr>";
    const tb = el("tbody", {}, tbl);
    [...DATA.v0.points].sort((a, b) => b.score - a.score).forEach(pt => {
      el("tr", {}, tb).innerHTML = `<td>${pt.label}</td><td>${pt.family}</td><td class="num">${fmt(pt.score, 3)}</td><td class="num">$${Number(pt.cost_per_100).toFixed(2)}</td><td class="num">${pt.cases}</td>`;
    });
  }
  if (DATA.v1_walk && DATA.v1_walk.styles) {
    const wc = el("div", { class: "card" }, refRow);
    el("h2", {}, wc, "Historical Reference: v1 Walk-Away SFT/RL (styles)");
    el("p", { class: "desc" }, wc, "Preserved directly from docs/walk-away/numbers.json (300 held-out seeds).");
    const tbl = el("table", {}, wc);
    el("thead", {}, tbl).innerHTML = "<tr><th>Run</th><th class='num'>All Mean</th><th class='num'>Deal</th><th class='num'>No-Deal</th><th class='num'>Held-Out</th></tr>";
    const tb = el("tbody", {}, tbl);
    for (const [k, v] of Object.entries(DATA.v1_walk.styles)) {
      el("tr", {}, tb).innerHTML = `<td class="mono">${k}</td><td class="num">${fmt(v.mean, 3)} ± ${v.se.toFixed(3)}</td><td class="num">${fmt(v.deal.mean, 3)}</td><td class="num">${fmt(v.no_deal.mean, 3)}</td><td class="num">${fmt(v.heldout.mean, 3)}</td>`;
    }
  }
}

// =============================================================================
// TAB 2: 4 PILLARS & ANTI-GAMING
// =============================================================================
function renderPillars() {
  const root = document.getElementById("tab-pillars");
  const summaryCard = el("div", { class: "card" }, root);
  el("h2", {}, summaryCard, "Anti-Gaming Verification Gate");
  el("p", { class: "desc" }, summaryCard, "Each multi-period pillar defines explicit exploit/adversary bots. A pillar passes iff every adversary scores strictly below every competent strategy.");
  const stbl = el("table", {}, summaryCard);
  el("thead", {}, stbl).innerHTML = "<tr><th>Pillar</th><th>Status</th><th class='num'>Best Adversary</th><th class='num'>Weakest Competent</th><th class='num'>Separation Margin</th><th class='num'>World Model</th></tr>";
  const stb = el("tbody", {}, stbl);
  for (const k of ["season", "demand", "warehouse"]) {
    const e = envs[k];
    const bestAdvName = e.adversaries.reduce((a, b) => e.players[a].mean > e.players[b].mean ? a : b);
    const weakCompName = e.competent.reduce((a, b) => e.players[a].mean < e.players[b].mean ? a : b);
    const ba = e.players[bestAdvName].mean;
    const wc = e.players[weakCompName].mean;
    const wm = e.players.symbolic_world_model.mean;
    const badge = e.anti_gaming_pass ? '<span class="badge pass">PASS</span>' : '<span class="badge fail">FAIL</span>';
    el("tr", {}, stb).innerHTML = `<td><strong>${e.pillar}</strong> <span class="mono" style="color:var(--faint)">(${k})</span></td><td>${badge}</td><td class="num">${fmt(ba, 3)} <span style="color:var(--faint)">${bestAdvName}</span></td><td class="num">${fmt(wc, 3)} <span style="color:var(--faint)">${weakCompName}</span></td><td class="num" style="color:var(--pass)">+${(wc - ba).toFixed(3)}</td><td class="num" style="color:var(--wm);font-weight:600">${fmt(wm, 3)}</td>`;
  }

  // Selector for detailed env scoreboard
  const pillRow = el("div", { class: "pill-row" }, root);
  const holder = el("div", {}, root);
  const envOrder = ["styles", "season", "demand", "warehouse", "one-deal", "shelf"];
  function showEnv(name) {
    pillRow.querySelectorAll("button").forEach(b => b.classList.toggle("active", b.dataset.env === name));
    holder.innerHTML = "";
    const e = envs[name];
    const card = el("div", { class: "card" }, holder);
    el("h2", {}, card, `${e.pillar} (${name})`);
    el("p", { class: "desc" }, card, `Seeds ${e.seeds[0]}..${e.seeds[1]} (n=${e.n}).`);
    const tbl = el("table", {}, card);
    el("thead", {}, tbl).innerHTML = "<tr><th>Agent</th><th>Role</th><th class='num'>Mean ± SE</th><th class='num'>Median</th><th class='num'>Min</th><th class='num'>Max</th></tr>";
    const tb = el("tbody", {}, tbl);
    const advSet = new Set(e.adversaries || []);
    const compSet = new Set(e.competent || []);
    const rows = Object.entries(e.players).sort((a, b) => b[1].mean - a[1].mean);
    for (const [ag, st] of rows) {
      let cls = "", role = '<span class="badge ref">baseline</span>';
      if (ag === "symbolic_world_model") { cls = "row-wm"; role = '<span class="badge wm">world model</span>'; }
      else if (ag === "reference_planner" || ag === "oracle" || ag === "style_oracle") { cls = "row-ref"; role = '<span class="badge ref">reference</span>'; }
      else if (advSet.has(ag)) { cls = "row-adv"; role = '<span class="badge adv">adversary</span>'; }
      else if (compSet.has(ag)) { role = '<span class="badge comp">competent</span>'; }
      el("tr", { class: cls }, tb).innerHTML = `<td class="mono">${ag}</td><td>${role}</td><td class="num">${fmt(st.mean, 4)} ± ${st.se.toFixed(4)}</td><td class="num">${fmt(st.median, 3)}</td><td class="num">${fmt(st.min, 3)}</td><td class="num">${fmt(st.max, 3)}</td>`;
    }
  }
  envOrder.forEach(name => {
    const b = el("button", { class: "pill-btn", "data-env": name }, pillRow, name);
    b.addEventListener("click", () => showEnv(name));
  });
  showEnv("demand");
}

// =============================================================================
// TAB 3: WORLD MODEL & ABLATIONS
// =============================================================================
function renderWorldModel() {
  const root = document.getElementById("tab-worldmodel");
  const card = el("div", { class: "card" }, root);
  el("h2", {}, card, "Ablation Study: Symbolic World Model Components");
  el("p", { class: "desc" }, card, "Removing Bayesian online belief updates, counterfactual rollouts, or invariant guards degrades performance across all four pillars.");
  const leg = el("div", { class: "legend" }, card);
  leg.innerHTML = `<span><i class="swatch" style="background:#0f766e"></i>Full World Model</span>
                   <span><i class="swatch" style="background:#94a3b8"></i>No Updates</span>
                   <span><i class="swatch" style="background:#64748b"></i>No Rollouts</span>
                   <span><i class="swatch" style="background:#f59e0b"></i>No Invariants</span>
                   <span><i class="swatch" style="background:#1d4ed8"></i>Best Heuristic</span>`;

  const svg = sEl("svg", { viewBox: "0 0 880 310" }, card);
  const pillars = ["styles", "season", "demand", "warehouse"];
  const W = 880, H = 310, padL = 62, padR = 24, padT = 22, padB = 56;
  const chartW = W - padL - padR, chartH = H - padT - padB;
  const yMax = 0.85;
  const yOf = v => padT + chartH * (1 - Math.max(0, Math.min(yMax, v)) / yMax);
  for (let y = 0; y <= 0.8501; y += 0.17) {
    const yy = yOf(y);
    sEl("line", { x1: padL, x2: W - padR, y1: yy, y2: yy, stroke: "#e4e4e7" }, svg);
    sEl("text", { x: padL - 8, y: yy + 4, "text-anchor": "end", fill: "#71717a", "font-size": 11, "font-family": "var(--mono)" }, svg, y.toFixed(2));
  }
  const slotW = chartW / pillars.length;
  pillars.forEach((p, idx) => {
    const e = envs[p];
    const series = [
      { key: "symbolic_world_model", color: "#0f766e" },
      { key: "wm_no_updates", color: "#94a3b8" },
      { key: "wm_no_rollouts", color: "#64748b" },
      { key: "wm_no_invariants", color: "#f59e0b" },
      { key: e.best_heuristic, color: "#1d4ed8" },
    ].filter(s => e.players[s.key] !== undefined);
    const bw = Math.min(28, (slotW - 44) / series.length);
    const startX = padL + idx * slotW + (slotW - bw * series.length - (series.length - 1) * 4) / 2;
    series.forEach((s, j) => {
      const val = e.players[s.key].mean;
      const x = startX + j * (bw + 4);
      const yT = yOf(val), yB = yOf(0);
      sEl("rect", { x, y: yT, width: bw, height: Math.max(2, yB - yT), rx: 3, fill: s.color }, svg);
      sEl("text", { x: x + bw / 2, y: yT - 5, "text-anchor": "middle", fill: "#18181b", "font-size": 9.5, "font-family": "var(--mono)" }, svg, val.toFixed(2));
    });
    sEl("text", { x: padL + (idx + 0.5) * slotW, y: H - padB + 22, "text-anchor": "middle", fill: "#18181b", "font-size": 12.5, "font-weight": 600 }, svg, p);
    sEl("text", { x: padL + (idx + 0.5) * slotW, y: H - padB + 37, "text-anchor": "middle", fill: "#71717a", "font-size": 10, "font-family": "var(--mono)" }, svg, `n=${e.n}`);
  });

  // Styles per-style breakdown
  if (envs.styles && envs.styles.by_style) {
    const sc = el("div", { class: "card" }, root);
    el("h2", {}, sc, "Hidden Brand-Style Breakdown (styles pillar)");
    el("p", { class: "desc" }, sc, "Bayesian categorical style inference identifies schedule, reciprocator, deadline, anchored, and impatient brands from public counter dynamics.");
    const tbl = el("table", {}, sc);
    el("thead", {}, tbl).innerHTML = "<tr><th>Hidden Style</th><th class='num'>high_holder</th><th class='num'>style_reader</th><th class='num'>symbolic_world_model</th><th class='num'>Δ vs style_reader</th></tr>";
    const tb = el("tbody", {}, tbl);
    for (const [st, vals] of Object.entries(envs.styles.by_style)) {
      const d = vals.symbolic_world_model - vals.style_reader;
      el("tr", {}, tb).innerHTML = `<td class="mono">${st}</td><td class="num">${fmt(vals.high_holder, 3)}</td><td class="num">${fmt(vals.style_reader, 3)}</td><td class="num" style="color:var(--wm);font-weight:600">${fmt(vals.symbolic_world_model, 3)}</td><td class="num">${fmt(d, 3)}</td>`;
    }
  }
}

// =============================================================================
// TAB 4: CONTINUAL LEARNING
// =============================================================================
function renderContinual() {
  const root = document.getElementById("tab-continual");
  const legCard = el("div", { class: "card" }, root);
  el("h2", {}, legCard, "5-Episode Continual Microworld Learning Curves");
  el("p", { class: "desc" }, legCard, "Compares stateless (fresh BeliefStore per episode), expansive memory (raw JSON log + naive unweighted average), and symbolic world model (compact typed BeliefStore + SurpriseLedger + Bayesian changepoint forgetting). Dashed amber line marks the Episode 3 regime shock in drifting suites.");
  const leg = el("div", { class: "legend" }, legCard);
  leg.innerHTML = `<span><i class="swatch" style="background:var(--wm)"></i>Symbolic World Model</span>
                   <span><i class="swatch" style="background:var(--exp)"></i>Expansive Memory (Raw JSON)</span>
                   <span><i class="swatch" style="background:var(--stat)"></i>Stateless</span>
                   <span><i class="swatch" style="background:var(--shock)"></i>Ep 3 Regime Shock</span>`;

  const grid = el("div", { class: "two-col" }, legCard);
  const labels = {
    warehouse_stationary: "Warehouse — Stationary",
    warehouse_drifting: "Warehouse — Drifting (Ep 3 Shock)",
    warehouse_drifting_shadow: "Warehouse — Drifting + 2 Shadow Eps",
    demand_stationary: "Demand — Stationary",
    demand_drifting: "Demand — Drifting (Ep 3 Shock)",
    season_drifting: "Season — Drifting (Ep 3 Shock)",
  };
  for (const [key, title] of Object.entries(labels)) {
    const c = cont[key];
    if (!c) continue;
    const box = el("div", { style: "border:1px solid var(--border);border-radius:8px;padding:12px 14px;background:var(--bg)" }, grid);
    el("div", { style: "display:flex;justify-content:space-between;align-items:baseline;margin-bottom:6px" }, box)
      .innerHTML = `<strong style="font-size:13px">${title}</strong><span class="mono" style="font-size:11px;color:var(--wm)">${c.compression_ratio.toFixed(1)}× smaller · ${c.n_worlds} worlds</span>`;
    const svg = sEl("svg", { viewBox: "0 0 420 185" }, box);
    const allVals = Object.values(c.agents).flatMap(a => a.ep_means);
    const yMin = Math.floor((Math.min(...allVals) - 0.05) * 10) / 10;
    const yMax = Math.ceil((Math.max(...allVals) + 0.05) * 10) / 10;
    const pL = 42, pR = 16, pT = 14, pB = 26, W = 420, H = 185;
    const xOf = i => pL + (W - pL - pR) * (i / (c.n_episodes - 1));
    const yOf = v => pT + (H - pT - pB) * (1 - (v - yMin) / Math.max(0.1, yMax - yMin));
    for (let g = 0; g <= 4; g++) {
      const val = yMin + (yMax - yMin) * (g / 4);
      const yy = yOf(val);
      sEl("line", { x1: pL, x2: W - pR, y1: yy, y2: yy, stroke: "#e4e4e7" }, svg);
      sEl("text", { x: pL - 6, y: yy + 3.5, "text-anchor": "end", fill: "#71717a", "font-size": 10, "font-family": "var(--mono)" }, svg, val.toFixed(2));
    }
    if (c.mode === "drifting") {
      const sx = xOf(2);
      sEl("line", { x1: sx, x2: sx, y1: pT, y2: H - pB, stroke: "#d97706", "stroke-width": 1.5, "stroke-dasharray": "4,3" }, svg);
    }
    for (let i = 0; i < c.n_episodes; i++) {
      sEl("text", { x: xOf(i), y: H - 8, "text-anchor": "middle", fill: "#52525b", "font-size": 10.5, "font-family": "var(--mono)" }, svg, "Ep " + (i + 1));
    }
    const drawLine = (ag, color, dash = "") => {
      const pts = c.agents[ag].ep_means.map((v, i) => `${xOf(i).toFixed(1)},${yOf(v).toFixed(1)}`).join(" ");
      sEl("polyline", { fill: "none", stroke: color, "stroke-width": ag === "symbolic_world_model" ? 2.6 : 1.9, "stroke-dasharray": dash, points: pts }, svg);
      c.agents[ag].ep_means.forEach((v, i) => {
        sEl("circle", { cx: xOf(i), cy: yOf(v), r: ag === "symbolic_world_model" ? 3.5 : 2.6, fill: color }, svg);
      });
    };
    drawLine("stateless", "#64748b", "3,3");
    drawLine("expansive_memory", "#c2410c");
    drawLine("symbolic_world_model", "#0f766e");
  }

  // Compression table
  const compCard = el("div", { class: "card" }, root);
  el("h2", {}, compCard, "State Memory Footprint & Post-Shock Recovery Summary");
  const tbl = el("table", {}, compCard);
  el("thead", {}, tbl).innerHTML = "<tr><th>Suite</th><th class='num'>Expansive Bytes</th><th class='num'>WM Bytes</th><th class='num'>Compression</th><th class='num'>Stateless Ep 4–5</th><th class='num'>Expansive Ep 4–5</th><th class='num'>WM Ep 4–5</th><th class='num'>Shifts Detected</th></tr>";
  const tb = el("tbody", {}, tbl);
  for (const [key, title] of Object.entries(labels)) {
    const c = cont[key];
    if (!c) continue;
    const st = c.agents.stateless, ex = c.agents.expansive_memory, wm = c.agents.symbolic_world_model;
    el("tr", {}, tb).innerHTML = `<td>${title}</td><td class="num">${fmtBytes(ex.final_bytes)}</td><td class="num">${fmtBytes(wm.final_bytes)}</td><td class="num" style="color:var(--wm);font-weight:600">${c.compression_ratio.toFixed(1)}×</td><td class="num">${fmt(st.ep4_5_mean, 3)}</td><td class="num">${fmt(ex.ep4_5_mean, 3)}</td><td class="num" style="font-weight:600;color:var(--wm)">${fmt(wm.ep4_5_mean, 3)}</td><td class="num">${wm.mean_shifts_detected.toFixed(1)}</td>`;
  }
}

// =============================================================================
// TAB 5: EPISODE TRACE & SURPRISE-LEDGER INSPECTOR
// =============================================================================
function renderTraces() {
  const root = document.getElementById("tab-traces");
  const card = el("div", { class: "card" }, root);
  el("h2", {}, card, "Interactive Episode Trace & Surprise-Ledger Inspector");
  el("p", { class: "desc" }, card, `Inspect deterministic held-out seed ${traces.warehouse.seed} step-by-step: realized outcomes, typed BeliefStore posteriors, InvariantGuard triggers, and high-surprise events.`);
  const pills = el("div", { class: "pill-row" }, card);
  const body = el("div", {}, card);

  function showTrace(pillar) {
    pills.querySelectorAll("button").forEach(b => b.classList.toggle("active", b.dataset.p === pillar));
    body.innerHTML = "";
    const tr = traces[pillar];
    const items = tr.cycles || tr.periods || [];
    const kpi = el("div", { class: "kpi-grid" }, body);
    const score = tr.result ? tr.result.score : 0;
    const lstat = tr.ledger_stats || {};
    const istat = tr.invariant_stats || {};
    [
      { label: "Episode Score", value: fmt(score, 3), cls: "wm", sub: `Seed ${tr.seed}` },
      { label: "Predictions Logged", value: String(lstat.total_predictions || 0), cls: "", sub: `${lstat.surprise_count || 0} high-surprise events` },
      { label: "Relative RMSE", value: fmtPlain(lstat.rmse || 0, 3), cls: "", sub: "Across episode beliefs" },
      { label: "Invariant Checks", value: String(istat.checks_run ?? istat.checks ?? 0), cls: "", sub: `${istat.violations_prevented ?? istat.interventions ?? 0} violations prevented` },
    ].forEach(k => {
      const box = el("div", { class: "kpi" }, kpi);
      el("div", { class: "label" }, box, k.label);
      el("div", { class: "value " + k.cls }, box, k.value);
      el("div", { class: "sub" }, box, k.sub);
    });

    if (items.length > 0) {
      const sb = el("div", { class: "slider-bar" }, body);
      el("span", { class: "mono", style: "font-weight:600" }, sb, pillar === "warehouse" ? "Cycle" : "Period");
      const inp = el("input", { type: "range", min: 1, max: items.length, value: 1 }, sb);
      const lbl = el("span", { class: "mono" }, sb, `1 / ${items.length}`);
      const detail = el("div", { class: "note" }, body);
      const updateStep = () => {
        const idx = Number(inp.value) - 1;
        lbl.textContent = `${inp.value} / ${items.length}`;
        const row = items[idx];
        detail.innerHTML = `<code style="font-size:12px;white-space:pre-wrap">${JSON.stringify(row, null, 2)}</code>`;
      };
      inp.addEventListener("input", updateStep);
      updateStep();
    }

    const cols = el("div", { class: "two-col" }, body);
    // BeliefStore regimes
    const bc = el("div", {}, cols);
    el("h3", {}, bc, "BeliefStore — Regime Posteriors");
    const regimes = (tr.beliefs && tr.beliefs.regime) || {};
    const btbl = el("table", {}, bc);
    el("thead", {}, btbl).innerHTML = "<tr><th>Latent Parameter</th><th class='num'>Mean</th><th class='num'>Std</th><th class='num'>n_obs</th></tr>";
    const btb = el("tbody", {}, btbl);
    for (const [rk, rv] of Object.entries(regimes)) {
      el("tr", {}, btb).innerHTML = `<td class="mono">${rk}</td><td class="num">${rv.mean.toFixed(4)}</td><td class="num">${Math.sqrt(rv.var).toFixed(4)}</td><td class="num">${rv.n_obs}</td>`;
    }
    if (tr.true_bias) {
      el("div", { class: "note" }, bc, `Ground-truth hidden weather bias (post-hoc audit only): ambient=${tr.true_bias.ambient}, cold=${tr.true_bias.cold}.`);
    }

    // SurpriseLedger events
    const lc = el("div", {}, cols);
    el("h3", {}, lc, "SurpriseLedger — Top High-Surprise Events");
    const ltbl = el("table", {}, lc);
    el("thead", {}, ltbl).innerHTML = "<tr><th>Step</th><th>Entity</th><th>Metric</th><th class='num'>Pred</th><th class='num'>Actual</th><th class='num'>z</th></tr>";
    const ltb = el("tbody", {}, ltbl);
    (tr.surprise_events || []).slice(0, 12).forEach(ev => {
      el("tr", {}, ltb).innerHTML = `<td class="mono">${ev.step}</td><td class="mono">${ev.entity}</td><td>${ev.metric}</td><td class="num">${Number(ev.predicted).toFixed(2)}</td><td class="num">${Number(ev.actual).toFixed(2)}</td><td class="num">${fmt(ev.z_score, 2)}</td>`;
    });
  }

  ["warehouse", "demand", "season"].forEach(p => {
    const b = el("button", { class: "pill-btn", "data-p": p }, pills, p);
    b.addEventListener("click", () => showTrace(p));
  });
  showTrace("warehouse");
}

renderOverview();
renderPillars();
renderWorldModel();
renderContinual();
renderTraces();
</script>
</body>
</html>
"""


def main() -> int:
    ap = argparse.ArgumentParser(description="Build standalone QCom-Bench v2 HTML report.")
    ap.add_argument("--data", type=Path, default=DEFAULT_DATA)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = ap.parse_args()

    payload = {
        "bench": json.loads(args.data.read_text()),
        "v0": json.loads(V0_PATH.read_text()) if V0_PATH.exists() else None,
        "v1_walk": json.loads(V1_WALK_PATH.read_text()) if V1_WALK_PATH.exists() else None,
    }
    raw_json = json.dumps(payload, separators=(",", ":")).replace("</", "<\\/")
    html = HTML_TEMPLATE.replace("__PAYLOAD_JSON__", raw_json)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(html)
    print(f"wrote {args.out} ({len(html):,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
