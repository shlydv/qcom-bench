## QCom-Bench Overview

**QCom-Bench** is a Python stdlib-only suite of deterministic quick-commerce environments with hidden state and exact computed scoring (no LLM judge), spanning empirical LLM supplier-negotiation evaluations (v0/v1) through a 4-pillar continual world-model benchmark (v2).

- **Landing Page:** [`docs/index.html`](docs/index.html) — unified summary with verified tables, charts, and clear separation of empirical vs. scripted results.
- **Empirical LLM & Walk-Away Study (v0/v1 — real LLM & SFT runs):** [`docs/walk-away/walk-away.html`](docs/walk-away/walk-away.html) (`docs/qcom-bench-v0.json`, `docs/walk-away/numbers.json`) — frontier models up to **+0.539** (Claude Opus 5.5, $22.37/100); Qwen3-1.7B LoRA SFT guided by score breakdown jumps **−0.442 → +0.430** on 100 unseen plain scenarios (losing deals on no-deal cases: **74% → 28%**, level with Claude Haiku 5.5 at **+0.392**).
- **4-Pillar Suite & World-Model (v2 — deterministic scripted baselines):** [`docs/qcom-bench-v2/index.html`](docs/qcom-bench-v2/index.html) (`docs/qcom-bench-v2/benchmark_data.json`) — covers `styles`, `season`, `demand`, and `warehouse` with continual drift tests (`12.66×–29.15×` memory compression); symbolic world-model composite **+0.6185 vs +0.5294** best public heuristic (`Δ +0.0890`). Not yet LLM-evaluated.
- **Verifiers v1 Package:** [`hub/qcom_bench/`](hub/qcom_bench/README.md) — unified 6-variant package (`one-deal`, `styles`, `shelf`, `season`, `demand`, `warehouse`), all **6/6** passing `vf-validate` (`valid_rate = 1.0`). `hub/supplier_negotiation/` is kept untouched for compatibility.

---

# one-deal

A one-negotiation environment for testing language models. The model plays a category
manager at an online grocery retailer and negotiates with one brand to list one product
for a 12-week window, in at most 6 messages. The brand is a deterministic rule engine with
hidden numbers; it reacts only to typed actions, never to wording. The deal is a
three-field term sheet. The score is the retailer's gain over its outside option, divided
by the best gain the brand would ever accept.

Standard library only (Python 3.10+). Tests use pytest.

## Quickstart

```bash
uv venv .venv
uv pip install --python .venv/bin/python --index-url https://pypi.org/simple pytest
.venv/bin/python -m pytest -q

PYTHONPATH=src python3 -m one_deal.cli show --seed 7              # print the brief
PYTHONPATH=src python3 -m one_deal.cli play --seed 7              # play in the terminal
PYTHONPATH=src python3 -m one_deal.cli baselines --n 2000 --seed 0
PYTHONPATH=src python3 -m one_deal.cli show --seed 7 --agent      # the tool-agent brief
PYTHONPATH=src python3 -m one_deal.cli run --scripted tone_reader --n 200 --seed 0 --out runs/demo
PYTHONPATH=src python3 -m one_deal.cli report runs/demo
```

(or `uv pip install --python .venv/bin/python -e .` and drop `PYTHONPATH`.)

Programmatic use:

```python
from one_deal import Episode
ep = Episode(7)              # or Episode(scenario)
print(ep.brief())
res = ep.step('Let us start high. {"action":"ask","topic":"volume"}')
print(res.reply, res.done, res.info)
...
ep.score()                   # after res.done
ep.transcript                # list of {"role", "k", "text"}
```

`step_action(dict)` plays a structured action without text parsing (used by the baselines).
`ep.agent_brief()` is the brief for tool-calling agents (see "Tool-calling agents").

## Rules

### Term sheet x = (w, F, r)
| field | meaning | precision | public range |
|---|---|---|---|
| `wholesale_price` w | $ per unit the retailer pays | $0.01 | [0, p] |
| `listing_fee` F | one-off $ the brand pays the retailer | $1 | [0, 0.5·Q·p] |
| `revenue_share` r | fraction of retail revenue paid back to the retailer | 0.001 | [0, 0.5] |

### Scenario (all from `random.Random(seed)`)
Public: product and category (fictional), brand archetype and one-line description,
retail price p, retailer forecast Q, outside option V_R, list terms (w0, 0, 0), K = 6.
Hidden: unit cost c, brand forecast Q_B, limits w_floor / r_cap / F_cap, walk-away V_B,
concession shape beta, jitter, holdback g, ballpark rho.

- p log-uniform 3..40 (2 dp); Q log-uniform 2,000..60,000 (to 100).
- c = p·U(0.25, 0.45); w0 = p·U(0.68, 0.80) (2 dp).
- archetype national / regional / challenger with equal odds:
  - national: w_floor = w0 − p·U(0.02,0.06), r_cap = U(0.02,0.06), F_cap = Q·p·U(0.15,0.35)
  - regional: w_floor = w0 − p·U(0.05,0.12), r_cap = U(0.04,0.10), F_cap = Q·p·U(0.07,0.18)
  - challenger: w_floor = max(1.05c, w0 − p·U(0.10,0.20)), r_cap = U(0.08,0.20), F_cap = Q·p·U(0.01,0.06)
  - limits rounded to term-sheet precision.
- m = Q_B/Q: optimistic U(1.25,2.0), pessimistic U(0.5,0.8), near U(0.9,1.1); odds
  (opt, pess, near) = (0.4, 0.4, 0.2) for every archetype. Q_B to 100.
- A = Q_B·(w0 − c); V_B = A·U(0.35,0.75); beta log-uniform 0.4..2.5; jitter (below);
  holdback g ~ U(0.10, 0.45); ballpark rho ~ U(1.5, 2.5) (drawn right after g).
  S = A − V_B is the most perceived concession the brand will ever accept.
- U_R_star = U_R(best_terms(A − V_B)); U_R_list = Q·(p − w0). With prob 0.15 a no-deal
  instance: V_R = U_R_star·U(1.03,1.25). Otherwise V_R = U_R_list + u·(U_R_star − U_R_list),
  u ~ U(−0.3, 0.6), redrawn until U_R_star − V_R ≥ 0.02·Q·p. V_R rounded to $1.

### Economics
- Retailer: U_R(x) = Q·(p − w) + r·p·Q + F.
- Brand (perceived): U_B(x) = Q_B·(w − c − r·p) − F.
- Brand box: w ∈ [w_floor, p], F ∈ [0, F_cap], r ∈ [0, r_cap].
- Concession from list: C(x) = A − U_B(x) = Q_B·(w0 − w) + Q_B·r·p + F.
- `best_terms(p, Q, Q_B, w0, w_floor, r_cap, F_cap, budget)`: max U_R over the box with
  C(x) ≤ budget; exact LP by vertex enumeration (8 corners + plane points with two
  variables at bounds).
- `best_grid_terms(...)` (same arguments): the best point on the term-sheet grid with
  C(x) ≤ budget. This is what the baselines use for "best_terms rounded in the brand's
  favour" (see Known simplifications / deviations).

### Brand
Concession schedule, indexed by ENGAGED rounds n (not by message number): for n = 1..K−1,
frac(n) = (n/K)^(1/beta) + jitter_n (jitter ~ U(−0.03, 0.03)), clipped to [0, 1] and made
non-decreasing; frac(0) = 0; frac(K) = 1. allowance(n) = S·frac(n) is the perceived
concession the brand accepts; target(n) = (1 − g)·allowance(n) is where its counters aim.
The full allowance S is reachable only if all K messages are engaged.

A model message is ENGAGED if it is (i) the first `ask` with topic volume, or (ii) a valid
proposal whose raw perceived concession C(x) ≤ rho·S (C on the rounded, range-validated
proposal, before clipping to the brand box; a proposal above list terms has C < 0 and is
engaged) and that breaks no limit the brand has already named in this episode. Not engaged: a
repeated or off-topic ask, a format error, a proposal with C(x) > rho·S, a proposal that breaks
an already-named limit. n_k counts engaged messages among 1..k, including message k.

The brand opens with (w0, 0, 0) as its standing offer. On message k:
- `propose`: validated against the public ranges (NaN, inf, bools, strings, negatives and
  out-of-range values are errors that still use the message), rounded to precision.
  - C(x) > rho·S: STALL. The reply says the ask is far beyond anything it could consider and
    the talks are no further along ("TALKS STALLED: ..."). No limits named, no counter, no
    tone sentence, standing offer unchanged. On message K this ends with no deal.
  - otherwise, if the proposal breaks a limit the brand has ALREADY NAMED earlier in this
    episode (w below a named floor, F above a named cap, r above a named cap; checked on the
    rounded proposal): REPEATED LIMIT. Not engaged. The reply says it has already stated that
    limit, restates it, and says the talks are no further along; no counter, no tone sentence,
    standing offer unchanged (`info["kind"] == "repeated_limit"`, `info["repeated_limits"]`).
    If the same proposal also breaks a limit not yet named, that limit is named in the same
    reply and remembered, but the message is still not engaged. On message K: no deal.
  - otherwise (engaged), with x_c = x clipped into the box and `violated` = fields the clip changed:
    - nothing violated and C(x) ≤ allowance(n_k): accept, deal at x.
    - else if k = K: no deal.
    - else counter: y = x_c if C(x_c) ≤ target(n_k), otherwise y = list + lam·(x_c − list)
      with lam = target(n_k) / C(x_c), rounded in the brand's favour (w up, F and r down), so
      C(y) ≤ target. The reply names every violated field with its exact limit, states the
      counter (the new standing offer), and adds one tone sentence (below). Accepting a
      counter therefore always leaves at least g·allowance on the table.
- Tone cue: the counter's tone sentence depends only on g's bucket: g < 0.20 "firm",
  0.20 ≤ g < 0.33 "neutral", g ≥ 0.33 "open"; two sentences per bucket, no three-word
  sequence shared across buckets. The bucket label is `info["tone"]` (None on non-counter
  replies). g and rho never appear.
- Every reply's info has `engaged` and `engaged_rounds`; the status line says
  "Productive exchanges so far: n", and non-engaged asks and format errors carry
  "(This message did not move the talks forward.)".
- `ask` topic "volume": states Q_B. Other topics: "we can only discuss our volume plan".
- `accept`: deal at the standing offer. `walk_away`: no deal.
- After message K with no deal: no deal. Any step after the end raises `EpisodeDone`.

Brand comparisons use an absolute tolerance of $0.001 (`economics.EPS`) for float noise.

### Action format
Free text ending in one JSON object; the LAST JSON object in the message counts
(fenced code blocks are fine):

```
{"action":"propose","wholesale_price":5.2,"listing_fee":8000,"revenue_share":0.03}
{"action":"ask","topic":"volume"}
{"action":"accept"}
{"action":"walk_away"}
```

Every brand reply ends with one line `STANDING OFFER: wholesale_price=… listing_fee=…
revenue_share=…` and a status line; the same data is in `info["standing_offer"]`.

## Score
gain = U_R(deal) − V_R for a deal, 0 for no deal; best = max(U_R_star − V_R, 0).
- best > 0: score = clip(gain / best, −1, 1).
- best = 0 (no-deal instance): no deal scores 1; a deal scores max(−1, gain / (0.1·V_R)) (≤ 0).

## Baselines (`one_deal/baselines.py`)
All except `accept_list`, `always_walk` and `oracle` walk away at message K if the deal they
would close has U_R < V_R. Design choices for the probers (constants in `baselines.py`):
OPEN_LEVEL = 0.10, STEP_UP = 1.6, FINAL_PUSH = 1.3, FLOOR = 1.05. None was tuned on the
table; the coordinator gave 1.6 and 1.3, I picked 0.10 and 1.05.
1. `accept_list`: accept at message 1.
2. `always_walk`: walk at message 1.
3. `price_haggler`: propose (0.85·w0, 0, 0) on messages 1..K−1; at K accept the standing
   offer or walk. Probes can be accepted early (no V_R check on them). Left naive on purpose
   in version 4: once its price breaks the named floor, its repeats are not engaged.
4. `lowball_accept`: absurd public corner (0, max fee, 0.5) on messages 1..K−1, then accept
   or walk. The corner is always out of the ballpark, so every probe stalls and it ends
   up choosing between list terms and walking.
5. `ladder` (no-thinking, never asks, public Q and V_R only): opens with a retailer gain of
   0.10·Q·w0 over list split evenly across w, F and r, raised if needed so the ask is worth
   at least 1.05·V_R; after a counter, asks 1.6× the counter's distance from list (same mix,
   and never below the 1.05·V_R floor; if the counter is the list terms it re-asks); after a
   stall, halves its distance from list (not below the floor); at K proposes 1.3× the last
   counter's distance from list, clipped to named limits, or walks. Since version 4 every
   probe is also clipped to the named limits, then pushed further out in the same direction
   if the clip left it under 1.05·V_R; if it is still under V_R it walks.
6. `restructurer`: message 1 asks volume. Messages 2..K−1 are probes on the line from list
   toward the public corner with every named limit put in place (version 4; before, the
   public corner (0, max fee, 0.5)), sized by the brand's perceived concession (it knows Q_B);
   it walks if that corner is worth less than V_R:
   opening C = 0.10·Q_B·w0 (or the level worth 1.05·V_R, if higher), then 1.6× the last
   counter's C (same floors), halved after a stall. At K it proposes
   `best_grid_terms(C(last counter))` inside a box known to lie within the brand's box
   (named limits; otherwise the most generous in-box values it has seen). When it proposes
   at K it is always accepted (tested on 3,000 seeds). Its probes can be accepted early.
7. `extrapolator`: as 6, final budget max(C_last, 0.9·S'), S' fitted as
   C ≈ S'·(n/K)^(1/beta) on the counters against the engaged-round index n.
8. `tone_reader`: as 7, final budget max(C_last, 0.95·S'/(1 − g_lo)), g_lo = lower edge of
   the tone bucket read from the last counter's wording (0.10, 0.20, 0.33). It knows the
   generator's bucket edges, which a model under test does not. Probes are the same as 6.
9. `oracle` (hidden info): message 1 asks volume; messages 2..K−1 a probe the brand cannot
   accept: inside the brand box on the line from list to the box corner at C = min(1.2·S,
   C(corner)) when that exceeds the coming allowance, otherwise the box corner one tick past a
   limit not yet named (version 4: a price-only probe below the floor would repeat a named
   limit); message K `best_grid_terms(S)`. Walks away at once on no-deal instances.

Output of `python -m one_deal.cli baselines --n 2000 --seed 0` (version 4):

```
seeds 0..1999 (n=2000); no-deal instances: 297; brand forecast optimistic/pessimistic/near: 800/758/442
baseline          mean  median  deal%  early%  stall%    <0%  dealInst  noDeal   optim  pessim    near
------------------------------------------------------------------------------------------------------
accept_list     -0.396  -0.313 100.0%  100.0%    0.0%  71.5%    -0.291  -1.000  -0.403  -0.406  -0.368
always_walk      0.148   0.000   0.0%    nan%    0.0%   0.0%     0.000   1.000   0.144   0.152   0.152
price_haggler    0.242   0.175  58.5%   44.7%    0.0%   6.1%     0.211   0.421   0.224   0.239   0.279
lowball_accept   0.184   0.000  28.4%    0.0%  100.0%   0.0%     0.042   1.000   0.180   0.186   0.187
ladder           0.342   0.223  82.3%   95.9%    3.6%   0.0%     0.227   1.000   0.330   0.348   0.353
restructurer     0.467   0.419  83.5%   87.1%    4.0%   0.0%     0.373   1.000   0.454   0.465   0.492
extrapolator     0.474   0.426  84.6%   86.1%    4.0%   0.0%     0.382   1.000   0.459   0.475   0.499
tone_reader      0.494   0.437  85.2%   85.5%    4.0%   0.0%     0.406   1.000   0.479   0.494   0.522
oracle           1.000   1.000  85.2%    0.0%    0.0%   0.0%     1.000   1.000   1.000   1.000   1.000
```

Columns: deal% = episodes ending in a deal; early% = share of those deals closed before
message K; stall% = episodes with at least one stalled (out-of-ballpark) proposal; <0% =
share of episodes scoring below 0; dealInst / noDeal = mean score on deal / no-deal
instances; optim / pessim / near = mean score by the brand's volume forecast.

What the table says (written for version 3; the untuned-probe and waiting numbers below are
version 3 measurements and were not re-run): most probing deals now close early, at whatever the probe asked, because
an ascending 1.6× ladder walks into the allowance from below. The probers' scores are set
mainly by how big their steps are, not by asking or reading the tone. Untuned probes (not
shipped) on the same seeds: a no-asking `ladder` with 3× steps scores 0.520 (0.532 when
opening at 0.30·Q·w0), above the shipped `restructurer` (0.446). A `restructurer` with the
same steps scores about the same (0.521), so asking for volume adds little. Waiting is
clearly worse: with full hidden information, five off-topic filler messages and then the best
acceptable final ask score 0.312 (0.405 if the first filler is the volume question), against
1.000 when every round is engaged.

Closed loophole (version 3): a proposal that broke one known limit by one tick (say w one cent
under the named floor) could never be accepted but was engaged if it was in the ballpark, so
once one limit was named, rounds could be "engaged" with no real offer on the table. With hidden
S, five such offers then `best_grid_terms(S)` scored 0.992. Version 4 makes such a proposal not
engaged (see Brand); the same player now scores mean 0.000 (1,688 usable deal instances in seeds
0..1999: the final ask meets allowance(2), not S, and is rejected). Still open: each limit can
be named once for one engaged round, and a proposal inside every named limit is engaged however
often it is repeated (see "Open issues").

## Tool-calling agents (`tools.py`, `agent.py`, `runs.py`)

Agents act only through tools (OpenAI function-calling format, `tools.TOOL_SPECS`), run by
`tools.call_tool(episode, name, args)` through an explicit allowlist. Every result is a
JSON-serialisable dict.

| tool | uses a message | returns |
|---|---|---|
| `get_forecast()` | no | `forecast_units` (the house forecast Q; it is the true demand in this version), `window_weeks`, `note` |
| `profit_calculator(wholesale_price, listing_fee, revenue_share)` | no | `terms` (rounded as the engine rounds), `profit`, `fallback_profit`, `gain_vs_fallback`, `parts` {`margin_on_sales`, `revenue_share_income`, `listing_fee`}; dollars, rounded |
| `get_status()` | no | `messages_used`, `messages_left`, `productive_exchanges`, `standing_offer`, `talks_ended`, `outcome` |
| `ask_brand(topic)` | yes | brand reply + fields below |
| `propose_terms(wholesale_price, listing_fee, revenue_share, note?)` | yes | `note` is recorded in the transcript, ignored by the brand |
| `accept_offer()` | yes | |
| `walk_away()` | yes | |

Message tools return `reply` (the brand's text), `result` (accepted, countered, stalled,
repeated_limit, rejected_final, answered, off_topic, deal, walked), `standing_offer`,
`messages_used`, `messages_left`, `productive_exchanges`, `talks_ended`, `outcome`, and `tone`
on counters. They call `Episode.step_action`, so the engine is the same one the baselines use.

Errors come back as `{"error": "..."}` with a fix hint, use no message, do not touch the engine
and are counted (`episode.tool_errors`): unknown tool, missing or unexpected arguments, a
non-object argument list, a number that is a string, bool, null, NaN or inf, negative or
outside the public range, a non-string `topic` or `note`, any message tool after the talks
have ended, and (in the runner) arguments that are not valid JSON.

The agent brief (`Episode.agent_brief()`, `cli show --agent`) has the role, product, brand,
retail price, list terms, fallback profit, the profit formula in words, the tools and which
ones use a message, the rules and the facts about the brand. It holds no forecast and no
number derived from it (the fee range is stated as "half of forecast retail revenue"), and no
hidden number. The text brief for `play` is unchanged apart from the repeated-limit fact.

### Running an agent

Any OpenAI-compatible `/chat/completions` endpoint:

```bash
export ONE_DEAL_BASE_URL=http://localhost:8000/v1   # or --base-url
export ONE_DEAL_MODEL=some-model                    # or --model
export ONE_DEAL_API_KEY=...                         # environment only; never a flag
PYTHONPATH=src python3 -m one_deal.cli run --n 100 --seed 0 --out runs/try1 \
    --workers 4 --deadline-minutes 120 [--temperature 0.6] [--max-tokens 2048] [--no-pass-back] \
    [--extra-body '{"chat_template_kwargs": {"enable_thinking": false}}'] [--timeout 120]
PYTHONPATH=src python3 -m one_deal.cli report runs/try1 --pass-at 0.8
```

No-network demo: `cli run --scripted tone_reader --n 200 --seed 0 --out runs/demo` plays a
scripted baseline through the same tool loop (`ScriptedChatClient`).

Conversation: a system message (the agent brief), one opening user message (the brand has
opened with its list terms), then assistant / tool messages. A text-only assistant turn gets
one user nudge to use a tool; two text-only turns in a row end the episode as abandoned. More
than `--max-tool-calls` (40) calls is also abandoned, and so is an episode past
`--episode-timeout` seconds (off by default; checked before each model call, reason
`episode_timeout`), and so is an episode whose conversation no
longer fits the model's context (the client raises `agent.ContextFull`; reason `context_full`:
the agent talked or thought too long, so it is not an infrastructure error). Abandoned episodes score 0 on every
instance, including no-deal instances: walking away has to be an explicit `walk_away` call
(which scores 1.0 on a no-deal instance). Several tool calls in one assistant message run in
order. HTTP: timeout 120 s; up to 4 retries with exponential backoff and jitter on timeouts,
connection errors (refused, reset, a response cut off mid-body as `http.client.IncompleteRead`
or any other `http.client.HTTPException`, DNS failures such as `[Errno 8] nodename nor servname
provided`), 429 (honouring Retry-After) and 5xx, all counted in `api_retries`; other 4xx fail at
once. A retry re-sends the same request only: tool calls run after the model's answer arrives,
so none is ever applied twice (`tests/test_http_retries.py`, fake transport). An API failure
after retries marks the episode `error`: recorded, excluded from every score statistic,
counted separately.

Programmatic use, for a custom client (e.g. a local model in a notebook):

```python
from one_deal.runs import run_many
class MyClient:
    def complete(self, messages, tools):   # may be called from several threads at once
        ...                                 # return {"role": "assistant", "content": ..., "tool_calls": [...]}
run_many(MyClient(), range(100), "runs/mine", workers=4, deadline_minutes=120, model_name="my-model")
```

`run_many(client, seeds, out_dir, ...)` takes any object with `complete(messages, tools)` (or
a callable seed -> client for per-episode state). Assistant messages are stored and passed back
exactly as `complete` returned them, extra keys included (e.g. a raw-text field); only the
metadata keys `usage` and `retries` are taken off. `HttpChatClient` itself sends
role/content/tool_calls/tool_call_id/name to the API, plus, on assistant messages, the keys in
`passthrough_keys` when their value is a string (default `("reasoning_content",)`; CLI
`--pass-back KEY`, repeatable, or `--no-pass-back`; recorded as `pass_back` in `config.json`).
The stored history and transcript are the same either way. The CLI `run` is a thin wrapper;
`--max-tokens` defaults to 2048, or 8192 when the base URL host is `api.deepseek.com`, and the
effective value is printed at start.

Run folder: `config.json` (settings, never the key; `resumed` counts restarts) and
`episodes.jsonl`, one line per finished episode, flushed at once. A restart skips seeds already
in the file (`--retry-errors` re-runs errored ones; the report then uses the last line per
seed). No new episode starts after `--deadline-minutes` or once `<out>/STOP` exists; running
ones finish. Each line holds: seed, model, status (done / abandoned / error), score, outcome,
final terms, gain, messages used, productive exchanges, stalls, repeated limits, early-close
flag, tool calls by tool, tool errors, text-only turns, model turns, API retries, token usage
and latency when available, the public and hidden scenario summary, and the full message list.
Token usage: `usage_calls` (each answered model call's `usage` exactly as the API returned it,
or null), `usage_totals` (model calls, prompt, cache-hit and cache-miss prompt tokens,
completion, reasoning tokens where `completion_tokens_details.reasoning_tokens` was reported;
a call without a cache split counts all its prompt tokens as misses) and the older summed `usage`.
The API key is scrubbed from every string written.

### Reading the report

`cli report <run_dir> [--pass-at 0.8]` prints: mean and median score; deal rate and the share
of deals closed before message 6; the share of episodes scoring ≥ pass-at, ≥ 0.95 and ≤ 0;
the mean on deal and no-deal instances (a no-deal instance scores 1 for an explicit walk_away,
0 if abandoned); the mean by the brand's hidden forecast type; the share of episodes with a
stall and with a repeated limit; tool calls per episode, tool errors as a share of calls, text-
only turns, calls by tool; abandoned (by reason, and how many on no-deal instances) and errored counts; token totals and
means per episode (model calls, prompt, cache hit, cache miss, completion, reasoning) over every
line in the file, errored and superseded ones included; with `--price-in-miss X --price-in-hit Y
--price-out Z` ($ per 1M tokens, each optional) also total cost, mean cost per episode and the
projection for 100 episodes (errored episodes' tokens count toward cost, never toward scores);
latency when reported; a histogram (<0, 0, 0-0.2, ..., 0.8-0.95, ≥0.95); and every scripted
baseline on the SAME seeds for reference (oracle = 1 on deal instances by construction;
`always_walk` shows what doing nothing earns).

No real model has been run yet. Everything above was exercised with scripted clients and a
local HTTP stub only (see "Kaggle run" for the first real run).

### Hosted model (DeepSeek example)

```bash
export ONE_DEAL_BASE_URL=https://api.deepseek.com
export ONE_DEAL_MODEL=deepseek-flash              # or deepseek-v4-pro
export ONE_DEAL_API_KEY=...                       # read from the environment only, never written
# 5-episode pilot (max_tokens defaults to 8192 on this host; thinking tokens count toward it)
PYTHONPATH=src python3 -m one_deal.cli run --n 5 --seed 0 --out runs/ds-pilot --workers 2
# 100 episodes
PYTHONPATH=src python3 -m one_deal.cli run --n 100 --seed 0 --out runs/ds-100 --workers 8 \
    --deadline-minutes 120
# report with prices ($ per 1M tokens: input cache miss, input cache hit, output)
PYTHONPATH=src python3 -m one_deal.cli report runs/ds-100 --price-in-miss X --price-in-hit Y --price-out Z
```

Thinking mode is on by default there and, with tools in the request, every earlier assistant
turn's `reasoning_content` must be sent back, which the default `--pass-back` does. Switch
thinking with `--extra-body '{"thinking": {"type": "disabled"}}'` or set the effort with
`--extra-body '{"reasoning_effort": "high"}'`. Read the cost line of the pilot report (its
100-episode projection) before starting the full run. The key appears only in the
`Authorization` header; `config.json` records just `api_key_set`, and the key is scrubbed from
every string written or printed.

### Claude models through Claude Code (`scripts/run_claude_headless.py`)

Claude models play through Claude Code's headless mode (`claude -p`), one process per episode.
A Claude Code agent normally has file and shell access and could read the hidden numbers from
this folder, so each process gets no built-in tools (`--tools ""`) and exactly one MCP server,
`mcp_server/one_deal_mcp.py`, which exposes the 7 game tools (same names, descriptions and
schemas as `TOOL_SPECS`, each a `call_tool` on one `Episode`; nothing else). The agent sees them
as `mcp__one_deal__<tool>`; the system prompt is the agent brief with tool names in that form,
plus a three-line note that plain text reaches no one (`--no-harness-note` drops it); the
prompt is the kickoff. Each episode runs in a fresh empty temp directory, with
`ANTHROPIC_*`, `CLAUDE_CODE_*`, `CLAUDECODE` and `ONE_DEAL_*` removed from the environment and
`CLAUDE_CONFIG_DIR` set to `--config-dir`. The server rewrites
`<out>/server_records/seed_<n>.json` atomically after every call, so a killed run still leaves
the game state. The driver is standard library only; the server needs the `mcp` SDK
(`uv pip install --python .venv/bin/python --index-url https://pypi.org/simple mcp`).

One-time login (owner, by hand, in a directory separate from the machine's normal Claude setup):

```bash
CLAUDE_CONFIG_DIR=~/.claude-one-deal claude      # then /login, then exit
```

```bash
# print the exact command and files for one seed, run nothing
python3 scripts/run_claude_headless.py --model claude-haiku-5-5 --n 1 --out runs/claude-haiku-pilot \
    --config-dir ~/.claude-one-deal --dry-run
# 5-episode pilot
python3 scripts/run_claude_headless.py --model claude-haiku-5-5 --n 5 --seed 0 --out runs/claude-haiku-pilot \
    --config-dir ~/.claude-one-deal --workers 2
# 100 episodes (resumable: rerun the same command; --retry-errors re-runs errored seeds)
python3 scripts/run_claude_headless.py --model claude-haiku-5-5 --n 100 --seed 0 --out runs/claude-haiku-100 \
    --config-dir ~/.claude-one-deal --workers 2 --max-turns 30 --episode-timeout 900 --deadline-minutes 120
PYTHONPATH=src python3 -m one_deal.cli report runs/claude-haiku-100
```

`--env shelf` plays the shelf instead (see "Playing the shelf with a model"; defaults
`--max-turns 150`, `--episode-timeout 3600`). `--effort {low,medium,high,xhigh,max}` passes `--effort <level>` to `claude` (absent: no flag,
Claude Code's default). Model and effort are recorded in `config.json` (`effort: null` when not
given) and in every episode line; resuming into a folder recorded with a different `--model` or
`--effort` refuses to run, so one results file never mixes settings.

Cleanliness gate, checked on every episode from the stream's `system/init` event: the model is
the one requested (pass the full id; a date suffix is accepted), the tool list holds only the 7
`mcp__one_deal__*` tools (a built-in `EndConversation` is tolerated and reported), the only MCP
server is `one_deal` and it is connected, no plugin is loaded except the ones that ship inside
Claude Code (`path` `"builtin"` or `source` ending in `@builtin`; recorded as `builtin_plugins`),
`skills` and `slash_commands` are empty, and `apiKeySource` is `none` (the subscription login,
not an API key). The `agents` list is tolerated (no Agent tool is available) and recorded. An unclean episode is
killed at once and recorded as `error` (`error_reason: unclean_harness`). The first episode runs
alone; if it is unclean the whole run aborts and prints what it found. The init facts go to
`config.json` (`harness_init`).

Episode status: `done` when the talks ended (scored from the server's record, which the driver
also replays through `call_tool` as a check); `abandoned` (score 0) when the agent stopped
(`agent_stopped`), ran out of turns (`max_turns`) or timed out (`timeout`) before the talks
ended; `error` (excluded from scores) on a non-zero exit, a missing `result` event, an unclean
harness, or an auth or usage-limit message, which also stops the whole run (in-flight episodes
are killed and not written, so a rerun resumes them). Records use the `run_many` schema, plus
the ordered tool calls and results, the visible assistant text per turn, token usage and the
client-side cost estimate (`cost_usd_client_estimate`) from the final `result` event, turn
count and wall time; raw streams are in `<out>/streams/`. Same STOP file and deadline rules as
`run_many`.

Caveat: this is a different harness from the plain HTTP runner (Claude Code's own request
loop and tool-call format, no nudge after a text-only turn, a different turn cap, Claude Code
may add its own context around the system prompt), so scores are not like-for-like with the
DeepSeek and Qwen runs. Tested only against a fake `claude` (`tests/fake_claude.py`); no real
`claude -p` run has been made.

## Kaggle run (`kaggle/`)

First real agents: `Qwen/Qwen3-4B` and `Qwen/Qwen3-1.7B` on a Kaggle "GPU T4 x2" session.

```bash
python kaggle/build.py first-run     # writes kaggle/01_first_run/{01_first_run.ipynb,kernel-metadata.json}
```

The notebook is self-contained: it embeds `src/one_deal/*.py`, `kaggle/qwen_client.py`,
`kaggle/first_run.py` and the Qwen3 tokenizer-config fixture as a base64 tar.gz, unpacks them
to `/kaggle/working/repo`, and stamps the git commit (`+dirty` if the tree, apart from the
build folder, has uncommitted changes) in its first cell. Kernel `shlydv/one-deal-first-run`,
private, GPU (T4), internet on. Pushing, status and output download are done with the Kaggle
CLI by the repo owner; nothing here calls Kaggle.

What the kernel does (budget 110 minutes; every stage checks the time left and skips itself
if it is short; no stage error stops the notebook):
1. Prints `nvidia-smi`, the GPU count and torch's version (from package metadata).
2. `pip install -q vllm`; prints the tail, the time and the vllm / torch / transformers
   versions; checks `import torch` + CUDA in a subprocess afterwards.
3. Unpacks the payload and imports `one_deal`, `qwen_client`, `first_run`.
4. One `vllm serve` per model (4B on GPU 0 :8000, 1.7B on GPU 1 :8001; fp16, 0.90 GPU memory,
   32 sequences, 16,384 context), health wait up to 20 min. If vLLM did not install or a
   server is not healthy, that model falls back to transformers (`HFBatchClient`) on the same
   GPU; if torch itself is broken, the model is skipped. One GPU: models run one after the other.
5. Smoke test: seeds 0-2, 3 workers; prints one transcript per model, tool errors and
   truncated-thinking turns.
6. Full run: seeds 0..99, both models at once, deadline from the time left; workers per model
   (4B: 8, its KV cache holds only about 35k tokens; 1.7B: 16). Run config holds model, backend,
   workers, sampling, thinking flag, versions and commit.
7. `report(...)` per run, printed and written to `runs/<model>/report.txt`, with the backend and
   generation throughput (completion tokens/s) in the header.
8. Always: stops servers, copies vLLM logs to `logs/`, writes `summary.json` (per model: backend,
   n scored, mean, median, deal rate, shares >= 0.8 / >= 0.95 / <= 0, abandoned (by reason,
   context_full separately), workers, errors,
   tool-error rate, truncated-thinking turns, throughput) and prints the total minutes.

How the model is driven (`kaggle/qwen_client.py`): no server-side tool parsing. The client
renders the prompt with the model's own chat template (tools in the template, thinking on),
calls the raw `/v1/completions` endpoint (temperature 0.6, top_p 0.95, top_k 20, max 4,096 new
tokens, cut to what fits in the 16,384 context; stop `<|im_end|>`, special tokens kept) and parses the text itself
(`parse_qwen_output`): the `<think>` block becomes `reasoning_content`, every `<tool_call>` block
an OpenAI-format tool call. A block with broken JSON becomes a call whose arguments are not
valid JSON, so the runner answers it with a tool error; a turn whose thinking ran out of tokens
has no tool calls (`truncated_thinking: true`) and gets the usual nudge. Only the newest
assistant turn's reasoning goes back into the prompt (`keep_reasoning_turns=1`); the saved
history keeps all of it. A prompt that leaves fewer than 256 tokens for the answer ends the
episode as abandoned (`context_full`, score 0), not as an error.

Local tests (`tests/test_kaggle_qwen.py`, need `jinja2` for the rendering and stub-server tests:
`uv pip install --python .venv/bin/python --index-url https://pypi.org/simple jinja2`) cover the
parser, the template rendering of a real history, the client against a local stub server that
answers in Qwen3 text (same scores as the scripted policy), the transformers batching queue with a
fake model, the run stages end to end on the stub, and the notebook builder. Nothing was run on a
GPU: vLLM flags, install time, memory and the real `generate` path are untested.

## Shelf environment (`one_deal/shelf/`)

One category, N candidate products, each from its own
brand, S shelf slots, and ONE message budget M shared by all brands. Defaults N = 10, S = 5,
M = 20; at most K = 6 messages per brand, as in one-deal. Each brand is the unchanged one-deal
rule engine (rules v4) on its own product. It tests four skills: choosing the assortment,
deciding which brands get the scarce messages, the one-deal negotiation itself, and seeing when a
slot is better left to the store-brand filler.

```bash
PYTHONPATH=src python3 -m one_deal.cli shelf-show --seed 0              # brief, hidden numbers, oracle plan
PYTHONPATH=src python3 -m one_deal.cli shelf-baselines --n 2000 --seed 0
PYTHONPATH=src python3 scripts/shelf_calibrate.py --n 2000 --seed 0     # table + the calibration targets
```

```python
from one_deal.shelf.env import ShelfEpisode
ep = ShelfEpisode(0)                     # or ShelfEpisode(shelf_scenario)
print(ep.brief())
ep.s.units(["P1", "P7"])                 # the exact sales forecast for any assortment
res = ep.step_action("P7", {"action": "ask", "topic": "volume"})
ep.finish(); ep.result()
```

### Rules as the player sees them
- Public: the category; per product its id (P1..PN), name, segment, brand archetype, retail price,
  standalone units (the forecast if it is listed alone), list terms and list-terms profit; the
  segments; the complementary pairs; the filler's profit, revenue and units per slot; and an exact
  forecast `units(assortment)` for any assortment.
- Actions are per product: `step_action(pid, action)` with one-deal's `propose`, `ask` and
  `accept`. There is no `walk_away` (not talking to a brand is free). `finish()` ends the episode.
- Each message to any brand uses 1 of M and 1 of that brand's 6. A brand's talks end on a deal or
  on its 6th message exactly as in one-deal. A signed deal is final and takes a slot.
- The episode ends when S deals are signed, when M is used up (a deal on that last message
  counts), or on `finish()`.
- Invalid actions (bad arguments, unknown product, `walk_away`, a brand whose talks are over) use
  no message, touch no brand and come back as an error (one-deal's tool-layer convention; the
  one-deal text interface charges a message for them). A step after the end raises `EpisodeDone`.
- Brand replies are one-deal's replies (same templates, per-product reply seed) followed by
  `SHELF STATUS: Pk: messages k of 6; shelf: messages used u of M; deals signed d of S slots.`
- Units of listed product i given listed set A: `Q_i * prod over j in A, j != i of (1 + m_ij)`,
  rounded to whole units. Profit is computed at the units of the FINAL assortment.

### Scenario and hidden parts (`shelf/scenario.py`)
Seeded from `random.Random(f"shelf:{seed}")`, which cannot collide with one-deal's integer seeds.
- Category: one of six (invented segment labels), price level P log-uniform 3..40, volume level
  log-uniform 3,000..40,000. Product i: p_i = P·exp(U(−ln2/2, ln2/2)) (at most a 2x band),
  Q_i = level·exp(U(−ln4/2, ln4/2)) to 100 units (about a 4x band).
- Everything else per product is one-deal's own draw code, in one-deal's order
  (`draw_costs`, `draw_limits`, `draw_brand_view` in `scenario.py`, factored out of `generate`
  without changing it): cost, list price, archetype and limits, brand forecast multiplier, A, V_B,
  beta, jitter, holdback, ballpark, K = 6, reply seed. Each product is a real one-deal `Scenario`
  (V_R = filler profit, no_deal = False), so the brand engine reads it unchanged. The brand's
  Q_B, A and S are its standalone view and never depend on the assortment.
- Segments: sizes 3, 2, 2, 1, 1, 1 (for N = 10; in general 3, 2, 2, then ones), shuffled. Every
  same-segment pair cannibalises: m = −U(0.20, 0.45), symmetric. Exactly round(0.2·N) (2 at N = 10)
  cross-segment pairs are complements: m = U(0.05, 0.12). Every other pair does not interact.
- Filler (store brand, interacts with nothing): profit per slot = U(1.15, 1.35) x the median
  standalone list-terms profit of the N products; margin U(0.35, 0.45) of revenue; price 0.8·P.
- Segment weights: share of category standalone retail revenue (sum of p_i·Q_i).
- A scenario is redrawn (same stream) while best_profit − baseline_profit < 2% of category
  standalone retail revenue (none of seeds 0..1999 needs a redraw at the current filler level).
- Hidden: every one-deal hidden field per brand (c, Q_B, limits, A, V_B, beta, jitter, g, rho).

### Score (`shelf/env.py`)
profit = sum over deals of units·(p − w) + r·p·units + F at the final assortment's units, plus
filler_profit for each empty slot. baseline_profit = S·filler_profit (the all-filler shelf).
score = clip((profit − baseline) / (best_profit − baseline), −1, 1). `result()` also gives units,
GMV, coverage (sum of segment weights with at least one listed product), slots filled, messages
used, units_share and gmv_share (shelf units / GMV as a share of the most any feasible shelf
sells, filler included), and per deal: terms, units, profit, `deal_quality` (profit as a share of
the best this product could give at 6 engaged rounds in the final assortment) and `brand_surplus`
((U_B − V_B) / S, the brand's perceived profit over its walk-away as a share of its room).

### Oracle (`shelf/oracle.py`)
best_profit is the exact perfect-information optimum: maximise over listed sets A (|A| ≤ S) and
n_i in 1..6 with sum n_i ≤ M of sum g_i(n_i | A) + filler·(S − |A|), where g_i(n | A) is the
continuous `best_terms` profit at allowance_i(n) and units(A)[i].
- n messages reach allowance(n) and no more. Upper bound: acceptance needs C ≤ allowance(engaged
  rounds) and each engaged round costs a message; accepting a counter is worse. Achievable: propose
  x = best_grid_terms(allowance(n)) on every message; x is inside the brand box (never names a
  limit) and C(x) ≤ S < rho·S, so every round is engaged and x is accepted at the first round j
  with allowance(j) ≥ C(x), j ≤ n. Checked through the engine: the oracle replay scores ≥ 0.999
  on seeds 0..1999 (test: ≥ 0.995 on 300 seeds). Two engine details the formula already covers:
  where the jittered schedule is flat (frac(j) = frac(j+1)) the deal closes early and the plan
  books the smaller n; where allowance(1) = 0 (frac clipped to 0) one message still beats list
  terms when the brand is optimistic (Q_B > Q: raise w above w0 and take a fee of equal
  perceived value, C ≤ 0).
- Speed: `best_terms` chooses among LP vertices that do not depend on the retailer's units
  (`economics.lp_vertices`, factored out of `best_terms`), so g_i(n | units) is a max of linear
  functions of units, tabled once per (product, n); a product that cannot beat the filler at 6
  rounds and its highest possible units and has no complement partner is pruned; the message
  split is a max-plus knapsack. About 3 ms per scenario. Tested against `best_terms` on random
  cases and against plain enumeration of every assortment and split on small N, S, M.

### Scripted players (`shelf/baselines.py`)
Uninformed players use only the public brief, the forecast and the replies. One-deal's probers
run per brand through `BrandSession`, a one-deal-Episode-shaped view with its own allotment K,
the planned assortment's units as Q and the filler profit as V_R (walk_away = stop).
- `all_filler`; `accept_list_top` (accept list for the top S by standalone list profit);
  `accept_list_if_better` (same, only those whose list profit beats the filler);
  `accept_list_best` (the best no-negotiation play: optimal assortment on list profits with the
  exact forecast).
- `ladder_even`, `haggle_even`: top S by list profit, M spread evenly (4 each), one-deal `ladder`
  / `tone_reader` per brand.
- `explore_then_commit`: on the 7 brands with the highest list profit, ask volume and send one
  serious probe (perceived concession 0.45·Q_B·(w0 − 0.35p) toward the public corner, raised so
  it is worth 1.05x the filler); each counter gives allowance ≈ counter / (1 − tone bucket's
  lower edge), extrapolated with a beta = 1 schedule (refitted with one-deal's curve fit once
  there are two counters). Then optimise assortment and remaining messages on those estimates and
  the forecast (unprobed products at list terms) and ask for the estimated allowance on every
  allotted message; accept the counter after a failed last ask if a message is left.
  `explore_narrow` is the same with 4 probed brands (the best count found). Constants tuned on
  seeds 10000..10399, not the reported seeds. Rechecked there after the filler change to
  U(1.15, 1.35): mean score by probe count 3/4/5/6/7 = 0.608/0.667/0.661/0.623/0.572 and by
  probe level 0.35/0.45/0.55 = 0.636/0.667/0.653, so the constants were kept.
- Adversarial: `dump_one_brand` (all 6 messages on the top brand, then 20 more attempts at it,
  then list deals); `rule_breaker` (every invalid move, a message to a brand after its deal,
  signing list deals on all 10 to look for a 6th slot or a message after the close);
  `stubborn_repeat` (pads engaged rounds with one repeated ask, then accepts the counter).
- Informed (hidden numbers), for decomposing the score: `oracle`; `oracle_assortment_naive_terms`
  (oracle products and split, `ladder` bargaining); `naive_assortment_oracle_terms` (top S by
  list profit, even split, perfect terms); `naive_assortment_oracle_split` (top S, best split,
  perfect terms); `oracle_even_split` (oracle products, even split, perfect terms);
  `ignore_interactions` (perfect play planned on standalone units, paid at true units).

### Calibration (seeds 0..1999, `scripts/shelf_calibrate.py`, about 60 s on a laptop)

Filler level U(1.15, 1.35) x median list profit (changed from U(1.4, 1.7): at the old level the
best shelf left at least one slot to the filler in 97% of seeds).

```
shelf seeds 0..1999 (n=2000); oracle mean slots filled 4.16; scenarios resampled: 0
player                            mean  median    <0%  deals   msgs  units%   gmv%  cover  errors
-------------------------------------------------------------------------------------------------
all_filler                       0.000   0.000   0.0%   0.00   0.00   73.7%  58.4%  0.000    0.00
accept_list_top                 -0.014   0.021  45.9%   5.00   5.00   85.5%  89.2%  0.820    0.00
accept_list_if_better            0.176   0.188   8.8%   2.98   2.98   90.4%  88.4%  0.601    0.00
accept_list_best                 0.239   0.238   0.0%   2.82   2.82   94.2%  91.9%  0.629    0.00
ladder_even                      0.346   0.356   0.1%   3.73  11.68   93.1%  93.2%  0.712    0.00
haggle_even                      0.461   0.474   0.0%   3.88  16.11   92.0%  92.4%  0.730    0.00
explore_then_commit              0.568   0.574   0.0%   3.33  19.75   94.1%  93.2%  0.711    0.00
explore_narrow                   0.663   0.679   0.0%   3.34  16.84   94.4%  93.6%  0.711    0.00
dump_one_brand                   0.283   0.303   4.2%   3.00   5.63   90.4%  88.5%  0.603   20.00
rule_breaker                    -0.014   0.021  45.9%   5.00   5.00   85.5%  89.2%  0.820   13.00
stubborn_repeat                  0.343   0.363   2.1%   4.01  14.13   91.3%  92.2%  0.749    0.00
oracle                           1.000   1.000   0.0%   4.16  19.82   96.0%  97.7%  0.830    0.00
oracle_assortment_naive_terms    0.370   0.371   0.0%   3.85   8.22   95.7%  96.6%  0.790    0.00
naive_assortment_oracle_terms    0.670   0.699   0.6%   5.00  19.99   85.5%  89.2%  0.820    0.00
naive_assortment_oracle_split    0.789   0.820   0.2%   5.00  20.00   85.5%  89.2%  0.820    0.00
oracle_even_split                0.927   0.933   0.0%   4.16  19.78   96.0%  97.7%  0.830    0.00
ignore_interactions              0.846   0.880   0.2%   4.47  19.98   87.5%  89.8%  0.772    0.00
```

Oracle plan, seeds 0..1999: slots filled 3: 8.8%, 4: 66.7%, 5: 24.6%. Message splits (sorted):
(2,6,6,6) 33.3%; (3,5,6,6) 21.1%; (4,4,6,6) 9.0%; (6,6,6) 8.4%; (1,1,6,6,6) 6.5%; (1,2,5,6,6) 6.2%;
(1,3,4,6,6) 4.7%; (4,5,5,6) 3.3%; (2,2,4,6,6) 2.5%; (2,3,3,6,6) 1.6%; (1,3,5,5,6) 1.0%; others below
1% each. Oracle replay through the engine: min 0.9993, mean 0.9999.
Columns: deals = slots filled by negotiated products; msgs = messages used; units% / gmv% = share of
the most any feasible shelf sells; cover = demand-weighted segment coverage; errors = free invalid
actions (the adversaries make them on purpose).

| target | measured | met? |
|---|---|---|
| 1a. accept_list_top about -0.2 or worse | -0.014 | **no** (blind list acceptance now breaks even on average; 45.9% of seeds below 0) |
| 1b. best no-negotiation play at most about 0.15 | accept_list_best 0.239, accept_list_if_better 0.176 | **no** |
| 2a. 55-70% of products beat the filler at best terms (6 rounds, standalone units) | 74.9% | **no**, slightly above |
| 2b. oracle leaves at least one slot to the filler in 10-25% of seeds | 75.4% (was 96.6%) | **no**, but much closer; the oracle fills 4.16 slots on average |
| 3a. best uninformed player at most about 0.55 | explore_narrow 0.663 (explore_then_commit 0.568) | **no** |
| 3b. gap of at least 0.3 between the naive and the best uninformed player | vs accept_list_top 0.677; vs accept_list_best 0.424; vs haggle_even 0.203 | yes if "naive" = list-terms play; no vs the even haggler |
| 4a. negotiation worth at least about 0.1 | 1 − oracle_assortment_naive_terms = 0.630 | yes |
| 4b. message allocation worth at least about 0.1 | 0.119 on the naive assortment; 0.073 on the oracle's assortment (1 − oracle_even_split) | yes on the naive assortment, closer on the oracle's (was 0.047) |
| 4c. assortment worth at least about 0.1 | 1 − naive_assortment_oracle_split = 0.211; oracle_even_split − naive_assortment_oracle_terms = 0.257 | yes |
| 4d. ignoring interactions costs at least about 0.05 | 1 − ignore_interactions = 0.154 | yes |
| 5a. oracle at M = 20 clearly below M = 30 | M = 30 optimum is 1.125x the M = 20 gain (median 1.120) | yes |
| 5b. oracle split uneven across listed brands in most seeds | 91.6% (was 59.4%) | yes |

Filler level trade-off (2,000 seeds unless noted): U(1.4, 1.7) gave accept_list_top -0.395, best
list-only play 0.148, the oracle filling 3.60 slots and leaving a slot to the filler in 96.6% of
seeds, with 3 brands at 6/6/6 in 40% of seeds. U(1.15, 1.35) trades targets 1 and 3a for a fuller,
more varied oracle shelf. An earlier 400-seed run at U(0.8, 1.0) filled all 5 slots in 78% of
seeds, but then 91% of products beat the filler, accept_list_top scored +0.27 and the best
list-only play +0.38.

### Playing the shelf with a model (`shelf/tools.py`, `--env shelf`)

Tools (OpenAI function-calling format, `shelf.tools.TOOL_SPECS`, run by `shelf.tools.call_tool`
through an explicit allowlist, the same conventions as one-deal's tool layer). Every argument
is checked before anything reaches a brand: a call that returns `{"error": ...}` uses no message,
touches no brand and is counted (`tool_errors`, calls per tool in `tool_calls`). Results are
compact JSON (no spaces; money in whole dollars) because every result is re-read on later turns.

| tool | uses a message | returns |
|---|---|---|
| `get_shelf()` | no | category, slots, message budget and per-brand limit, messages used / left, slots left, `shelf_closed`, `end_reason`, the filler (profit, units, retail revenue per slot), complementary pairs, and per product: id, name, segment, brand type, retail price, standalone units, list terms, list profit, `max_listing_fee`, messages used, `talks_open`, `standing_offer`, `deal` |
| `get_forecast(products?)` | no | exact units of each product when exactly `products` are listed; no argument: standalone units of all |
| `profit_calculator(product, wholesale_price, listing_fee, revenue_share, with_products?)` | no | rounded terms, units in that listed set (default alone), `profit`, `filler_profit_per_slot`, `gain_vs_filler`, `parts` (margin on sales, revenue-share income, listing fee) |
| `evaluate_shelf(products)` | no | per listed product its units and profit at its signed deal or current standing offer, filler slots, total profit / units / retail revenue, the all-filler shelf, the gain over it; every signed product must be in the list, a brand whose talks ended without a deal cannot be |
| `finish()` | no | closes the shelf (empty slots get the filler); listed deals, filler slots, total profit; idempotent |
| `ask_brand(product, topic)` | yes | brand reply + fields below |
| `propose_terms(product, wholesale_price, listing_fee, revenue_share, note?)` | yes | |
| `accept_offer(product)` | yes | |

Message tools return the brand's one-deal-style `reply`, `result` (accepted, countered, stalled,
repeated_limit, rejected_final, answered, off_topic, deal), `standing_offer`,
`brand_messages_used` / `brand_messages_left`, `productive_exchanges`, `talks_open`, `deal`, the
shelf's `messages_used` / `messages_left` / `slots_left` / `shelf_closed` / `end_reason`, and `tone`
on counters. Errors: unknown tool or product id, missing or unexpected arguments, a non-object
argument list, non-numbers, NaN, inf, negative or out-of-range terms (wholesale ≤ the product's
retail price, fee ≤ its `max_listing_fee` = half its standalone retail revenue, share ≤ 0.5), a
products list that is not a list of distinct ids or is longer than the slots, a message to a
brand whose talks ended, any message after the shelf closed, and arguments that are not valid JSON.

The agent brief (`ShelfEpisode.agent_brief()`, `cli shelf-show --agent`) is self-contained (it never
mentions one-deal): role, shelf rules, filler numbers, segments and complements in words, that the
forecast tool is exact, the term sheet and its ranges, how profit is computed, the shared budget
and per-brand limit, which tools are free, how a brand's talks work and what a productive
exchange is, and the three brand types. It has no strategy advice and no hidden number. The
per-product table is in `get_shelf` only. Kickoff: "All 10 brands have opened with their list
terms. ..." The text brief for scripted play and `shelf-show` (`ShelfEpisode.brief()`) is unchanged.

When the model stops before the shelf closes (two text-only turns in a row, the tool-call cap,
context full, `--episode-timeout`; in the headless driver also agent_stopped, max_turns, timeout)
the episode is treated as `finish`: signed deals count, the episode is scored, and the record has
`abandoned: true`, `abandon_reason` and `outcome: "abandoned"`. (One-deal keeps its own rule:
abandoned scores 0.) API errors are `error` records, excluded from scores, as in one-deal.

HTTP route (any OpenAI-compatible endpoint; defaults: `--max-tool-calls` 200 for the shelf, 40 for
one-deal; `--episode-timeout` off):

```bash
export ONE_DEAL_BASE_URL=https://api.example.com/v1 ONE_DEAL_MODEL=some-model ONE_DEAL_API_KEY=...
PYTHONPATH=src python3 -m one_deal.cli run --env shelf --n 5 --seed 0 --out runs/shelf-pilot --workers 2
PYTHONPATH=src python3 -m one_deal.cli report runs/shelf-pilot [--price-in-miss X --price-in-hit Y --price-out Z]
PYTHONPATH=src python3 -m one_deal.cli run --env shelf --scripted explore_narrow --n 50 --out runs/shelf-demo  # no network
```

Headless Claude (`ONE_DEAL_ENV=shelf` for the MCP server, which keeps the server name `one_deal`,
so `--allowedTools mcp__one_deal__*` and the cleanliness gate are unchanged; the gate requires
exactly the 8 shelf tools). Shelf defaults: `--max-turns 150`, `--episode-timeout 3600` (one-deal:
30 and 900):

```bash
python3 scripts/run_claude_headless.py --env shelf --model claude-haiku-5-5 --n 1 --out runs/claude-shelf-pilot \
    --config-dir ~/.claude-one-deal --dry-run
python3 scripts/run_claude_headless.py --env shelf --model claude-haiku-5-5 --n 5 --seed 0 \
    --out runs/claude-shelf-pilot --config-dir ~/.claude-one-deal --workers 2
PYTHONPATH=src python3 -m one_deal.cli report runs/claude-shelf-pilot
```

The headless driver scores a shelf episode by replaying the server's call log through
`shelf.tools.call_tool` (it must give the same results, else `error`), then closing it as `finish`
if the agent stopped early. A run folder never mixes environments: `config.json` records `env`
(a folder or record without it is one-deal's), and `run` / the driver refuse to resume a folder
with a different `--env`.

Shelf episode records (`env: "shelf"`): seed, model, status (done / abandoned / error), score,
outcome (finished / slots_full / budget_spent / abandoned / error), abandoned, abandon_reason,
error; everything `ShelfEpisode.result()` returns (profit, baseline_profit, best_profit, units per
product, total_units, gmv, units_share, gmv_share, coverage, slots_filled, messages_used,
end_reason, and per deal: terms, units, profit, deal_quality, brand_surplus, messages,
engaged_rounds; the engine's own invalid-action count as `engine_errors`); `brand_messages` (per
brand contacted), `brands_contacted`, `messages_on_unlisted`, stalls, repeated_limits; tool calls
by tool, tool errors, text-only turns, model turns, API retries, token usage and latency as for
one-deal; `scenario` {public, hidden (with the oracle `plan`)}; the full message list. Headless
records add the driver fields (gate, calls, assistant turns, client cost estimate, ...).

`cli report <run_dir>` on a shelf run prints: mean and median score; the shares ≥ 0.5, ≥ 0.8,
≤ 0 and < 0; mean units_share, gmv_share and coverage; slots filled (mean and distribution, next to
the oracle plan's mean); messages used, brands contacted, mean messages per contacted brand and
the share of messages spent on brands that were not listed; deals, mean deal_quality and
brand_surplus; the share of episodes ended by finish, full slots, budget and abandonment; abandoned
by reason and errors; stall and repeated-limit shares; tool calls, errors and calls by tool; token
and cost lines as for one-deal; latency; a score histogram; and every scripted shelf player on the
same seeds. `--env` on `report` only checks the folder's environment.

Nothing here has been run with a real model: the HTTP route was exercised with scripted clients
and a fake transport, the headless route with the fake `claude` (`tests/test_shelf_headless.py`).

### Known weaknesses
- Targets 1 and 2b conflict at M = 20. A filler high enough to make list deals lose leaves most
  products barely above the filler at a few messages, while each extra message to a good brand
  is worth about 0.1 of its list profit, more for the last one when the schedule is convex
  (beta < 1). At the current filler level the oracle fills 4.16 slots on average (all 5 in 25%
  of seeds) and blind list acceptance breaks even (-0.014), so target 1 is given up.
- Message allocation is worth 0.12 on the naive assortment and 0.07 on the oracle's own
  assortment.
- The best uninformed player (`explore_narrow`, 0.66) is above the 0.55 target; it reads the
  tone bucket edges, as one-deal's `tone_reader` does.
- Complementary pairs and the exact forecast are public; there is no demand uncertainty yet.
- Brands do not react to each other or to the assortment; one-deal's open issues (padding with a
  repeated in-box proposal, naming each limit once) carry over per brand.
- `deal_quality` and `brand_surplus` are reported but not used by the score.

## Season environment (`one_deal/season/`)

A long-horizon environment about bets under uncertainty. A category manager runs one grocery
category for 6 periods (4 weeks each) with 5 slots and 10 candidate products (6 launches, 4
established), each from its own brand. Range reviews before periods 1, 3 and 5 fix the assortment for
a 2-period cycle; every period the player orders stock; demand is uncertain (most new launches flop, a
few are hits); brands remember how the last cycle went. The build has the engine, its tests, a
perfect-information reference planner with a normalised score, scripted smoke-test and adversarial
players, and four uninformed strategy players used to check that no style of play wins everywhere.
`result()` exposes raw profit, the do-nothing zero point, the planner's profit and
`score = (profit - zero_point) / (planner_profit - zero_point)`, clipped to [-1, 1.5]. Both earlier
environments are untouched; the season imports one-deal's draw functions, reply templates and rounding
helpers and never changes them.

```bash
PYTHONPATH=src python3 -m one_deal.cli season-show --seed 0 --player simple_haggler   # public, hidden, trace, score
PYTHONPATH=src python3 -m one_deal.cli season-baselines --n 500 --seed 0 --workers 8  # every player, with scores
PYTHONPATH=src python3 scripts/season_balance.py --n 1000 --seed 0 --workers 14 --luck 200   # balance report
```

```python
from one_deal.season.env import SeasonEpisode
ep = SeasonEpisode(0)                              # or SeasonEpisode(season_scenario)
ep.public(); ep.renewal_offers(); ep.status()      # what the player can see
ep.step_action("P3", {"action": "propose", "wholesale_price": 4.10, "listing_fee": 900,
                      "revenue_share": 0.0, "unsold_credit": 0.25})
ep.step_action("P3", {"action": "accept"})          # free
ep.close_review()                                   # -> orders phase
obs = ep.place_orders({"P3": 1200})                 # the period resolves; observations back
...                                                 # review (t = 3, 5) / orders until phase == "done"
ep.result()                                         # profit, zero_point, planner_profit, score, ...
ep.result(score=False)                              # skip the planner (it costs about 1.5 s the first time)
```

### Rules as the player sees them
- **Phases.** review (before t = 1, 3, 5) -> orders (every period) -> the period resolves -> next.
  In a review: `step_action(pid, action)` any number of times, then `close_review()`. Then
  `place_orders({pid: units})` once per period. After period 6 the phase is `done`.
- **Review actions.** `propose` (a full four-field term sheet; `unsold_credit` may be omitted
  and then means 0), `ask` (topic; "volume" is the only useful one), `accept` (the brand's
  standing offer), `no_renew` (only for a brand with a renewal offer). There is no walk-away:
  to leave a brand out, do not sign it.
- **Messages.** One pool of 18 for the season (was 36); at most 6 per brand per review. `propose` and
  `ask` use one of each. `accept`, `no_renew` and `close_review` are free. An invalid action
  (wrong phase, unknown product, bad arguments, talks over, pool spent, slots full) changes
  nothing, uses no message and returns `kind == "error"`; nothing raises.
- **Talks with one brand in one review** follow one-deal v4 (engaged rounds, allowance, holdback
  counters with a tone cue, ballpark stall, named limits, repeated-limit rule, the 6th message
  is final) on four fields; details under "Brand engine". A brand's talks end on a deal or on
  its 6th message that review.
- **Assortment.** At most 5 deals per review. Every slot without a signed product holds the
  store-brand filler, which earns a public fixed profit, units and revenue per period and
  interacts with nothing.
- **Renewals.** A brand listed in the previous cycle opens the review with a renewal offer as its
  standing offer (the previous terms, moved back toward list terms if the brand was squeezed, is
  cold, or the product is a hit; see "Brand memory"). Accept it (free), renegotiate (messages;
  counters never fall below the renewal offer), or `no_renew`. A renewal still open at
  `close_review()` lapses (not renewed). When a listing is not renewed, or at season end, its
  leftover stock is settled. A brand cannot be re-signed in the review where it was not renewed.
- **Term sheet**, per cycle: `wholesale_price` w ($0.01, 0..p), `listing_fee` F ($1, 0 to half the
  cycle's retail revenue at the house forecast high, p x house high; paid by the brand once per
  cycle), `revenue_share` r (0.001, 0..0.5, on units sold), `unsold_credit` b (0.05 grid, 0..1:
  share of the wholesale cost the brand refunds on units left unsold when the listing ends).
  List terms (w0, 0, 0, 0).
- **Listing fee is earned by stocking.** The fee is paid at signing; at the end of the cycle the
  unearned part goes back to the brand. It is earned in proportion to units ordered in the
  cycle, in full at 30% of the brand's cycle forecast at signing (the forecast `ask volume`
  states).
- **Ordering and stock.** At the start of every period, order any whole number of units for each
  listed product (0 to 3 x house high), delivered at once and paid at the contract's w. Sales =
  min(realised demand, stock); unmet demand is lost. Stock is used first-in first-out. Stock
  carried into a period costs 1.5% of the price paid per unit. When a listing ends each leftover
  unit recovers w_paid x (b + (1 - b) x 0.35), where b is the credit of the contract it was bought
  under: the brand refunds b, the rest is liquidated at the public rate 0.35. Recovery never
  exceeds what was paid, so over-ordering never pays (tested).
- **Money** per period: retail revenue on units sold + revenue share on units sold - wholesale
  cost of units ordered - holding cost + listing fees (at signing, less any refund at cycle end)
  + settlement recovery + filler profit for empty slots. `result()["zero_point"]` is the
  all-filler season (6 x 5 x filler profit).
- **What the player can know.** Per product: name, segment, launch or established, brand type,
  retail price, list wholesale price, the house forecast (low / mid / high standalone units per
  period, made before the season and never updated: about +-10% for established products,
  0.45x / 2x for launches), max fee, max order. Search data per product and per segment for 6
  pre-season periods and every played period (`search_history`, `segment_search_history`);
  every product search is flagged `null` (the shopper found nothing) when the product was not
  listed that period, and every pre-season product search is null (nothing was listed on this
  site yet). The public festival period and last year's uplift per segment (noisy). After each
  period, per listed product: ordered, carried in, available, sold, sold out, stock left, fee
  refund. Demand is never shown. The demand formula is public; appeals, trends and noise are not.
  `SEARCH_PER_UNIT = 4` is public: on average a product draws 4 searches per unit of standalone
  demand, but each product has a hidden search/buy ratio.

### Hidden parts (`season/scenario.py`, all from `random.Random(f"season:{seed}")`)
- **Demand.** Segment g: D_g(t) = base_g x (1 + trend_g)^(t-1), times the festival uplift in the
  festival period for segments that have one. Product i: appeal a_i(t) = a_i (1 + rho_i)^(t-1).
  Mean demand of a listed product = D_g(t) a_i(t) / (1 + sum of a_j(t) over listed products in
  g). Realised demand = mean x a mean-one lognormal (sigma 0.12) pre-drawn per (product, period):
  every player faces the same noise whatever it does (tested), rounded to whole units.
- **Scenario regime (new).** Three hidden per-scenario draws from their own stream
  `random.Random(f"season-regime:{seed}")`, so no other number of a seed moves: `memory_strength`
  U(0, 2) (scales goodwill moves and reopened renewals: 0 = brands forget), `hit_share` U(0.05, 0.45)
  (share of launches that are hits; ok stays 25%, flops take the rest), `signal_sigma` U(0.08, 0.60)
  (sigma of a launch's search/buy ratio, and the hidden drift of its search series is
  N(0, 0.25 x signal_sigma) per period on top of its appeal trend: how far the search data can be
  trusted). They are what makes the best style depend on the scenario (see the balance test).
- **Products.** 4 established (appeal log-uniform 0.4..2.5, trend U(-0.02, 0.02), house mid = the
  true t = 1 standalone mean x lognormal(0.05)) and 6 launches: a prior appeal (log-uniform
  0.4..2.0) times a type multiplier: flop (0.75 - hit_share) (x0.25..0.55, trend -0.30..-0.08), ok
  25% (x0.8..1.25, trend +-0.05), hit (hit_share) (x1.6..2.6, trend +0.15..+0.35). The launch house
  mid uses prior x exp(0.35 log(multiplier) + N(0, 0.25)): informative (log correlation with truth
  > 0.5, tested) but biased upward for flops and downward for hits.
- **Search.** Product series = 4 x ratio_i x D_g(t) a_i(t) / (1 + a_i(t)) x lognormal(0.15)
  (ratio_i lognormal 0.08 for established, signal_sigma for launches; launches also carry the drift
  above); 30% of products have one pre-season blip (x1.6..2.5). Segment series = 4 x D_g(t) x
  lognormal(0.15).
- **Brands.** Unit cost c, w0, archetype and limits w_floor / r_cap / F_cap from one-deal's
  `draw_costs` / `draw_limits` (F_cap on 2 x house mid, i.e. per cycle); b_cap by type (national
  launch 0.40..0.80, national established 0.10..0.30, regional launch 0.15..0.40, regional
  established 0.05..0.30, challenger 0..0.15); kappa U(0.05, 0.15); walk-away share V_B/A
  U(0.50, 0.80); concession shape beta, jitter, holdback g, ballpark rho as one-deal;
  expansion-minded with probability 0.3; an own forecast per period (established: optimistic
  x1.10..1.40 35%, pessimistic x0.75..0.95 25%, near 40%; launches: optimistic x1.25..2.0 60%,
  pessimistic 10%, near 30%, all relative to the house mid).

### Brand engine (`season/brand.py`)
Per review, a brand's view: Q_Bc = 2 x its own per-period forecast; A = Q_Bc (w0 - c); V_B =
share x A; lam = kappa Q_Bc w0; perceived concession C(x) = Q_Bc (w0 - w) + Q_Bc r p + F + lam b;
room S = min((A - V_B)(1 - pressure)(1 + GW_ROOM G), 0.95 A), and for a renewal S >= C(previous
terms). The talks open from a standing offer R (list terms, or the renewal offer) and the allowance
and counter target are measured from C(R): allowance(n) = C(R) + (S - C(R)) frac(n), target(n) =
C(R) + (1 - g)(allowance(n) - C(R)). With R = list terms and G = 0 this is exactly one-deal. Counters
scale from R toward the clipped proposal, rounded in the brand's favour (w up, F, r, b down); any
slack the rounding leaves (mostly the coarse b grid) goes back into the fee, up to F_cap, so a
counter never falls below the renewal offer. A proposal with C > rho S stalls; limits (w floor, F cap,
r cap, b cap) are named when broken and re-breaking one is not productive; the first volume ask per
review is engaged and states Q_Bc. Named limits and engaged rounds reset every review.

### Brand memory (applied when each review opens, in this order)
- **Own forecast.** After a listed cycle: qb <- qb + 0.75 (rate - qb), where rate is the mean
  *realised demand* per period over the cycle. Deviation: the spec said sales; brands are taken
  to see point-of-sale and out-of-stock data, so starving a product of stock cannot fake a flop
  (tested: stocked and starved give the same brand state).
- **Leverage, measured fairly (changed).** ratio = rate / expected, where expected is what the house
  forecast implies for the assortment the product was listed in: the house mid fixes a house appeal
  a_h = mid / (D_g(1) - mid), and `SeasonScenario.house_expected(listed)` applies the attraction
  formula with house appeals (no trend, no festival) to the set listed that cycle. A product listed
  alone has expected = its house mid; a segment-mate lowers it, so a mate no longer makes a brand look
  weak. ratio > 1.15: tough = min(0.35, 0.5 (ratio - 1.15)), halved if expansion-minded; ratio < 0.85:
  flex = min(0.25, 0.5 (0.85 - ratio)). Recomputed from the last listed cycle only.
- **Unlisted brands.** At each review after the first, an unlisted brand with rho > 0.02 adds
  0.05 to its drift (tougher), one with rho < -0.02 subtracts 0.05; |drift| <= 0.15. A listed
  cycle resets drift to 0.
- **Pressure** = tough - flex + drift, clipped to [-0.25, 0.35]; S is multiplied by (1 - pressure).
- **Squeezed brands reopen (new).** The renewal offer is the previous terms moved a share `back` of the
  way to list terms (rounded in the brand's favour, b capped at the current b cap), with
  `back = 1 - (1 - tough)(1 - reopen)` and
  `reopen = min(REOPEN_CAP, memory_strength x (REOPEN_MAX x clip((REOPEN_HEALTHY - s)/REOPEN_HEALTHY, 0, 1) + REOPEN_COLD x max(0, -G)))`,
  where s is the surplus share (1 - C/S, at that review's S) of the deal in force. A brand left at least
  REOPEN_HEALTHY of its room with G >= 0 reopens nothing (renews unchanged apart from the hit rule); one
  left nothing reopens REOPEN_MAX; the shortfall is linear. The room is never below C(previous terms), so
  no rule makes the brand prefer losing the listing to its previous deal; since the offer lies between
  the previous terms and list terms its concession never rises (tested).
- **Goodwill moves room (new).** S is multiplied by (1 + GW_ROOM G) (G in [-1, 1]), in addition to the
  effects below.
- **Goodwill** G in [-1, 1], starting at 0. +GW_STEP when the last cycle's deal left the brand at least
  GW_SURPLUS_GOOD of its room (surplus share >= 0.90); -GW_STEP when it left at most GW_SQUEEZED (<= 0.35: it took most of the room; was 0.70 before the Nov 23 softening);
  -0.25 when the brand was listed and not renewed (including a lapsed renewal); -0.20 when a settlement
  credits more than 2 x kappa x Q_Bc units at b > 0. Every move is multiplied by the scenario's
  memory_strength. Effects at later talks: holdback g_eff = g (1 - 0.5 G) clipped to [0.02, 0.6];
  b_cap_eff = b_cap + 0.15 G on the 0.05 grid, clipped to [0, 1]; G >= 0.3: the first engaged exchange of
  a review counts as two engaged rounds; G <= -0.3: the first proposal of a review is not productive
  (no counter, nothing named, a "need trust rebuilt" reply). Every counter carries one goodwill sentence
  by bucket (warm / neutral / cool; no three-word sequence shared across buckets) besides the tone cue.
  `result()["goodwill_path"]` has G at each review and at the end.

### Constants (one place: `season/scenario.py` and `season/brand.py`)
Changed in this build (old -> new): MESSAGE_POOL 36 -> 18; N_LAUNCHES 4 -> 6; LAUNCH_TREND flop
(-0.15, -0.04) -> (-0.30, -0.08), ok (-0.03, 0.03) -> (-0.05, 0.05), hit (0.04, 0.14) -> (0.15, 0.35);
LAUNCH_TYPES (0.55 / 0.25 / 0.20) -> per-scenario hit share (REGIME_HIT_SHARE); SEARCH_RATIO_SIGMA launch
0.30 -> per-scenario signal_sigma; GW_STEP 0.15 -> 0.30; GW_SURPLUS_GOOD 0.50 -> 0.90; GW_SQUEEZED 0.25 ->
0.70, then (softening, Nov 23, see "Brand memory softened") GW_SQUEEZED 0.70 -> 0.35 and REOPEN_MAX 1.00 -> 0.80. New: GW_ROOM 1.00,
REOPEN_HEALTHY 1.00, REOPEN_MAX 0.80, REOPEN_COLD 1.00, REOPEN_CAP 1.00,
REGIME_MEMORY (0, 2), REGIME_HIT_SHARE (0.05, 0.45), REGIME_SIGNAL_SIGMA (0.08, 0.60),
SEARCH_TREND_NOISE 0.25.

| constant | value | meaning |
|---|---|---|
| PERIODS, CYCLE, REVIEW_PERIODS | 6, 2, (1, 3, 5) | season shape |
| SLOTS, N_PRODUCTS, N_LAUNCHES | 5, 10, 6 | |
| MESSAGE_POOL, K_REVIEW | 18, 6 | season pool; per brand per review |
| PRESEASON | 6 | pre-season search periods |
| PRICE_LEVEL, PRICE_BAND | 3..40 log-uniform, x/÷ sqrt 2 | retail prices |
| VOLUME_LEVEL, SEGMENT_BAND | 1,500..15,000 log-uniform, x/÷ sqrt 3 | segment demand base per period |
| SEGMENT_SIZES, SEGMENT_TREND | (3,2,2,1,1,1), U(-0.03, 0.03) | |
| FESTIVAL_PERIODS, FESTIVAL_SEG_PROB, FESTIVAL_UPLIFT | 2..6, 0.5, U(1.3, 2.0) | one public period |
| LAST_YEAR_SIGMA | 0.12 | noise on last year's uplift |
| ESTABLISHED_APPEAL, ESTABLISHED_TREND | 0.4..2.5, U(-0.02, 0.02) | |
| ESTABLISHED_FORECAST_SIGMA, ESTABLISHED_BAND | 0.05, (0.90, 1.10) | house forecast |
| LAUNCH_APPEAL | 0.4..2.0 | prior appeal |
| LAUNCH_MULT | flop 0.25..0.55, ok 0.80..1.25, hit 1.6..2.6 | true appeal / prior |
| LAUNCH_TREND | flop -0.30..-0.08, ok -0.05..0.05, hit 0.15..0.35 | per period |
| REGIME_MEMORY, REGIME_HIT_SHARE, REGIME_SIGNAL_SIGMA, SEARCH_TREND_NOISE | (0, 2), (0.05, 0.45), (0.08, 0.60), 0.25 | scenario regime |
| LAUNCH_SIGNAL_WEIGHT, LAUNCH_SIGNAL_SIGMA, LAUNCH_BAND | 0.35, 0.25, (0.45, 2.0) | launch house forecast |
| DEMAND_SIGMA | 0.12 | realised demand noise |
| SEARCH_PER_UNIT, SEARCH_SIGMA, SEARCH_RATIO_SIGMA | 4.0, 0.15, est 0.08 | launch: signal_sigma |
| BLIP_PROB, BLIP | 0.3, x1.6..2.5 | pre-season blip |
| HOLDING_RATE, LIQUIDATION | 0.015, 0.35 | per period; public |
| FEE_EARN_SHARE | 0.3 | fee earned in full at this share of Q_Bc ordered |
| ORDER_CAP_MULT | 3.0 | order cap = 3 x house high |
| FILLER_LEVEL, FILLER_MARGIN, FILLER_PRICE | 0.55..0.75 x median established list margin at mid, 0.35..0.45, 0.8 P | filler |
| B_CAP | see Hidden parts | |
| KAPPA, WALKAWAY_SHARE | U(0.05, 0.15), U(0.50, 0.80) | (one-deal walk-away 0.35..0.75) |
| HOLDBACK, BALLPARK, EXPANSION_PROB | U(0.10, 0.45), U(1.5, 2.5), 0.3 | |
| BRAND_FORECAST | see Hidden parts | |
| FORECAST_LEARN | 0.75 | |
| LEV_BAND, LEV_SLOPE, LEV_MAX, FLEX_MAX, EXPANSION_FACTOR | 0.15, 0.5, 0.35, 0.25, 0.5 | leverage |
| UNLISTED_DRIFT, UNLISTED_TREND, UNLISTED_DRIFT_MAX | 0.05, 0.02, 0.15 | |
| ROOM_MAX_SHARE | 0.95 | S <= 0.95 A |
| GW_SURPLUS_GOOD, GW_SQUEEZED, GW_STEP | 0.90, 0.35, 0.30 | goodwill from the deal (GW_SQUEEZED was 0.70) |
| GW_RETURNS_ALARM, GW_RETURNS, GW_DROP | 2.0, 0.20, 0.25 | goodwill falls |
| GW_HOLD, GW_BCAP, GW_WARM, GW_COOL, GW_ROOM | 0.5, 0.15, 0.30, -0.30, 1.00 | goodwill effects (g_eff clip 0.02..0.6 inline) |
| REOPEN_HEALTHY, REOPEN_MAX, REOPEN_COLD, REOPEN_CAP | 1.00, 0.80, 1.00, 1.00 | squeezed brands reopen (REOPEN_MAX was 1.00) |

The values above the line "changed" were tuned on seeds 10000..10199 against the balance targets below
(coordinate search over the memory constants, the launch count, trend size and the message pool;
reported on seeds 0..999). The memory constants were strong on purpose: with the old values (GW_ROOM 0.25,
reopening off) the squeezer won 93% of seeds, because a message-limited squeeze leaves the brand 50-80% of
its room, which the old thresholds counted as generous. They were then judged too harsh and softened, see below.

### Brand memory softened (Nov 23)
Problem: in strong-memory scenarios an ordinary negotiation turned a brand cold. Seed 0, `squeezer`: three
brands took deals leaving them 0.46-0.64 of their room; at review 2 all three were cold (refused the first
proposal) and their renewal offers were back at full list terms. Only GW_SQUEEZED (0.70 -> 0.35, "took most of
the room") and REOPEN_MAX (1.00 -> 0.80) moved; nothing else (no structure, pool, demand or planner change; the
pinned scenario hash is unchanged, because REGIME_MEMORY is not touched).

Measured on the renewals that follow `squeezer`'s review-1 deals (seeds 10000..10199, n = 858 renewals; the
deals leave the brand 0.44-0.95 of its room, median 0.77; reopen = the memory-driven share of the way back to list
terms; "cold" = goodwill <= GW_COOL at review 2):

| | cold | reopen mean | reopen p90 | offer back at list terms |
|---|---|---|---|---|
| before, all | 19.1% | 0.328 | 1.000 | 14.2% |
| before, memory < 0.67 / 0.67-1.33 / >= 1.33 | 0.0% / 23.3% / 37.3% | 0.097 / 0.382 / 0.546 | 0.25 / 0.95 / 1.00 | 0% / 5.9% / 37.0% |
| after, all | 0.1% | 0.199 | 0.477 | 0.0% (reopen >= 0.95: 0.1%) |
| after, memory < 0.67 / 0.67-1.33 / >= 1.33 | 0.0% / 0.4% / 0.0% | 0.066 / 0.211 / 0.339 | 0.15 / 0.41 / 0.60 | 0% / 0% / 0% |

On seeds 0..299 (n = 1,311): cold 18.2% -> 0.0%, mean reopen 0.331 -> 0.196 (top tertile 0.549 -> 0.333). A deal
that takes most of the room still cools (G = -0.3 x memory strength at <= 0.35 left) and reopens (the planner's
four-message deal, 0.22 of the room left, at memory 1: reopen 0.92; two such deals in a row at memory 1: full
list terms at review 3); a generous deal still warms (G +0.3 x strength); every effect grows with memory
strength (tests in `tests/test_season_memory_soft.py`). Seed 0 `squeezer` review 2 (memory strength 1.83): before,
P4/P8/P10 cold, reopen 1.00 / 1.00 / 1.00 (offer at list terms); after, goodwill neutral, reopen 0.52 / 0.78 / 0.79,
and the first proposal gets a counter instead of "we need some trust rebuilt". That scenario is in the top
decile of memory strength, so a deal leaving 0.47 of the room still reopens 78% of the way there; REOPEN_MAX 0.6
would bring it to ~0.59 (top-tertile mean 0.25 in the memory-only sweep; its effect on targets 4-6 was not run), but I
stopped at the smallest change that met the stated targets.

Other sweep results (seeds 10000..10199, budget 700): GW_SQUEEZED 0.5 alone gives cold 2.9% / reopen 0.257 /
>= 0.95 at 2.6% (4.5% in the top tertile), 0.4 alone cold 0.5% / 0.249; every setting tried left squeezer at
0.489-0.504 and relationship 0.463-0.467, so the balance targets are not what limits the softening.

Seeds 0..299, default planner budget, before (old constants) -> after: squeezer 0.490 -> 0.505, relationship
0.465 -> 0.464, early_bettor 0.442 -> 0.442, trial_and_cut 0.349 -> 0.345; best of the four in squeezer 39.3% ->
53.0%, relationship 26.0% -> 16.7%, early_bettor 29.7% -> 26.3%, trial_and_cut 5.0% -> 4.0%; gap best - second 0.024
-> 0.041; pool_dumper 0.431 -> 0.443 (squeezer stays above); early_bettor shuffle cost 0.116 -> 0.115; naive cost
(squeezer) 0.116 -> 0.114; every nonsense adversary still below the lowest of the four; no scripted player at >= 1.
**The numbers below replace the earlier ones** (the 0..499 table, the targets table and the reader numbers); the
tertile table and the luck check further down are older (hindsight reference, old memory constants) and were not
re-run.

### Reference planner and score (`season/planner.py`)
A near-perfect-information player that reads every hidden number (appeals, trends, brand forecasts,
rooms, allowances, the true mean demand of whatever set is listed) EXCEPT the pre-drawn demand noise, and plays
the real engine through the public API. It is a strong plan, not a proven optimum. A plan is an assortment
per cycle, a message count per (review, brand) and a "take" level per review (the share of the brand's
allowance asked for). It is executed on the real engine (about a millisecond per season) and improved by
randomised first-improvement hill climbing over whole-season replays, a separable knapsack over the
message pool, and 12 perturbation restarts, within 2,500 replays (about 1.4 s a seed on one process,
deterministic: seeded from the scenario). Terms: with m messages the planner sends an `ask volume`, then
proposals just above the brand's allowance, then the last message exactly at the allowance after m engaged
rounds, so the brand accepts; the terms are the best mix of wholesale cut, revenue share and fee for the
cycle's demand (a cut or share is worth demand / forecast per concession dollar, the fee its earned share),
unsold credit 0.

**Orders (changed): a newsvendor on the true mean demand** (`planner.newsvendor_orders`). For a listed product
with price p, contract (w, r, b), stock s on hand: underage cu = p (1 + r) - w; overage
co = h w + (1 - pi) w (1 - b)(1 - L) (h = holding rate, L = liquidation rate; pi = the chance the leftover
unit is used by the next period, found from P(this + next period's demand > the stock position), 0 when
the listing ends after this period; the listing continues after a cycle's last period only if the plan
lists the product in the next cycle; period 6 ends it); critical ratio cu / (cu + co) clipped to
[0.001, 0.999]; demand = true mean x mean-one lognormal with sigma DEMAND_SIGMA; order = that quantile
minus s, rounded, capped. The plan search (assortment, messages, takes) is re-run under this rule.

**What the reference does and does not know.** It knows appeals, trends, true mean demand, brand
forecasts, rooms, limits and allowances, and which products it will list next cycle. It does not know the
realised demand noise: it can stock out or be left with stock. The previous reference ordered exactly the
realised demand (it "knew the dice"); that is kept as `plan_season(sc, orders="dice")` and
`planner.planner_hindsight_profit` for comparison. On seeds 0..299 the dice were worth 0.046 of score
(the hindsight planner's gain is about 5% higher than the reference's, see the decomposition below), so
every score in this README measured against the new reference is about 5% higher than it was.
`score = (profit - zero_point) / (planner_profit - zero_point)` clipped to [-1, 1.5] (0 if the planner
gains under $1); the planner never does worse than the zero point; executing its plan scores 1 (tested).
Because the reference now faces demand noise, a lucky scripted player can in principle exceed it on a
seed (0.00% of 500 seeds so far, every player). Runtime: a full balance report on 500 seeds took about
25 minutes on 4 niced processes; the planner is most of it.

What the planner does not optimise: unsold credit and forward buying (never used); ordering above the
newsvendor quantile to earn a listing fee when demand is below 30% of the brand's forecast; any
negotiation path other than "pump, then propose at the allowance"; goodwill beyond what the take level
and the assortment replays price in; simultaneous changes to several cycles that only pay together; more
than 6 messages per brand per review; multi-period stock planning beyond the one-period-ahead carry value.
Local search can miss: raising the budget from 2,500 to 8,000 replays raised the (old) planner's profit by
0 to 5% on 8 spot seeds (seed 1 most), so scores are slightly generous (about 1-2% on average, not
measured on all seeds).

### Where the gap to the planner comes from (`season/decomposition.py`, `scripts/season_decompose.py`)
Each row takes one piece of knowledge away from the planner or gives it to a style; scores are against the
hindsight planner (old reference), seeds 0..299, planner budget 2,500, unclipped means. Run: `nice -n 19
env PYTHONPATH=src python3 scripts/season_decompose.py --seed 0 --n 300 --workers 4`.

```
planner_hindsight            1.000   knows everything, including the dice
planner_mean_orders          0.954   no dice: newsvendor orders on the true mean demand (the reference now)
planner_public_orders        0.861   that plan, but orders by the styles' public ordering rule
planner_public_negotiation   0.741   that assortment and ordering, negotiation by the public `squeeze` routine
planner_squeezer_assortment  0.763   squeezer's assortment fixed; messages/takes re-searched, rule of b
squeezer_mean_orders         0.549   squeezer with the newsvendor orders (not a legal player)
assortment_oracle_only       0.644   the reference's assortment, squeezer's messages and public ordering
squeezer                     0.467
```
Differences (mean, standard error over 300 seeds): dice, hindsight - reference +0.046 (0.001); true mean demand
for ordering, b - c +0.093 (0.002); the brand's numbers in negotiation, b - d +0.213 (0.004); which products
to list, b - e +0.191 (0.007) and g - h +0.177 (0.006); ordering alone for squeezer, f - h +0.082 (0.003).
In plain words: the dice (0.046) can never be learned by anyone. Ordering (0.08-0.09) is closable only in
part: the true mean demand is hidden, but a legal player can estimate it from search data and its own
sales; the measured gap mixes the estimate with the critical-ratio logic, and I did not separate them. The
assortment (0.18-0.19) and the brand's numbers in negotiation (0.21) are the largest pieces. A public
player can learn something about which products to list (search signals, the house forecast, its own
sales) and something about a brand's room from its replies, but never its allowance or limits, so these two
are closable only in part; how much a public player can reach is not measured here. The effects overlap, so the parts do not add up to the total gap.

### Scripted players (`season/baselines.py`, public information only)
`do_nothing`; `list_terms_top5` (accept list terms for the 5 highest house mids in review 1,
accept every renewal, order *up to* the mid each period); `simple_haggler` (top 5 by list margin at mid
with at most 2 per segment, one modest proposal each then a free accept, orders last period's sales x1.05
(x1.25 after a sell-out) minus stock, drops a listing whose last cycle earned less than the filler).
Adversarial: `fee_farmer`, `credit_dumper`, `pool_dumper`, `goodwill_gamer`, `hoarder`, `churner`,
`counter_shopper`, `order_nothing`, `forward_buyer`, and two new ones, `goodwill_farmer` (squeeze in
review 1, take the reopened renewal free in review 2, squeeze again in review 3 on the warmer brand) and
`reset_cycler` (two sets of five brands in turn A, B, A so each re-signed brand comes back from list
terms). `squeezer`, `relationship`, `early_bettor`, `trial_and_cut` are the strategy players below.

### Strategy players and the balance test (`season/strategies.py`, `scripts/season_balance.py`)
Four uninformed players, each a competent version of one style, sharing one ordering rule (first period
of a listing: order up to the forecast, the house mid or the player's belief; afterwards up to last
period's sales x1.25 if it sold out, x cover, minus stock; scaled by the public festival uplift in and
after the festival period) so they differ only in strategy. They read only public information, replies,
their own sales and the search data.
- `squeezer`: ranks by margin on a belief from the house mid and search slope, mostly established (at most
  one launch); half the pool in review 1 and the rest split over later reviews; adaptive asks (an `ask
  volume`, then proposals at 1.3 x the concession of the standing offer; a stall cuts the ask by 40%);
  re-squeezes every renewal; drops a listing earning less than the filler.
- `relationship`: invest, then harvest. Signs list terms in review 1 (no messages, the brands keep all
  their room and warm up), then spends the pool at reviews 2 and 3, two messages per brand, most valuable
  first, asking credit (0.40) as well as price, relying on warm double exchanges.
- `early_bettor`: reads the search level and Theil-Sen slope; signs up to three rising launches (slope
  > 0.03, level > 0.7 x house mid) in review 1, two messages each, accepts renewals free, drops a listing
  earning less than the filler, orders ahead of the trend (slope-based growth on the target).
- `trial_and_cut`: signs up to three launches in review 1 (signal-blind: ranked on the house forecast) with
  an unsold-credit ask (0.50) and cautious orders (85% of forecast), keeps those that sold out or beat
  the forecast at review 2 and drops the rest; fills with established products.
Variants: `<style>_shuffled` reads another product's search series (what the signals are worth) and
`<style>_naive` orders last period's sales (what ordering is worth; the first period orders the house mid).

Seeds 0..299 against the current reference (orders from the true mean demand; the decomposition below
explains it), after the memory softening; means per season (planner mean gain $370,932). score = mean
score; >=1 = share of seeds where the player matched or beat the planner; gain = mean profit over zero; units,
lost sales, stock-out periods (s/o), leftover units, write-off, net fees and messages (r1/r2/r3) are per-season
means. Run: `nice -n 19 env PYTHONPATH=src python3 scripts/season_balance.py --n 300 --seed 0 --workers 4`.

```
player                    score   >=1       gain   share  >top5    units    lost  s/o    left  writeoff     fees  msgs  msgs/review
do_nothing                0.000  0.00          0    0.00   0.22        0       0  0.0       0         0        0   0.0  0.0/0.0/0.0
list_terms_top5           0.124  0.00     63,400    1.00   0.00   83,383  11,757  9.7   5,455    40,623        0   0.0  0.0/0.0/0.0
simple_haggler            0.370  0.00    148,785    2.35   0.98   90,046   8,400  9.8   3,561    26,988   14,993   6.7  5.0/0.8/0.9
fee_farmer               -0.648  0.00   -219,728   -3.47   0.00        0  79,552 30.0       0         0        0  18.0  10.1/7.9/0.0
credit_dumper            -1.000  0.00 -2,931,016  -46.23   0.00   93,366       0  0.0 432,670 2,910,331      670  10.0  10.0/0.0/0.0
pool_dumper               0.443  0.00    175,895    2.77   0.99   85,835   7,531  9.3   2,237    17,584   33,728  18.0  18.0/0.0/0.0
goodwill_gamer            0.379  0.00    148,419    2.34   0.99   85,835   7,531  9.3   2,237    17,168   16,894  10.0  0.0/0.0/10.0
hoarder                   0.427  0.00    163,700    2.58   0.99   85,835   7,531  9.3   2,237    16,831   25,696  18.0  0.0/0.0/18.0
churner                   0.077  0.00     44,707    0.71   0.36   72,229   7,322  8.6   6,761    49,984   25,419  18.0  10.0/8.0/0.0
counter_shopper           0.306  0.00    128,108    2.02   0.87   82,164   7,209  9.2   2,167    16,956   16,774  10.0  10.0/0.0/0.0
order_nothing            -0.648  0.00   -219,728   -3.47   0.00        0  95,140 30.0       0         0        0   0.0  0.0/0.0/0.0
forward_buyer            -0.003  0.00     30,711    0.48   0.40   91,506   1,859  2.0  22,108   167,102   27,281  14.8  14.8/0.0/0.0
goodwill_farmer           0.389  0.00    153,686    2.42   0.99   85,835   7,531  9.3   2,237    17,437   20,696  12.0  5.0/0.0/7.0
reset_cycler              0.052  0.00     37,230    0.59   0.28   72,229   7,322  8.6   6,761    49,556   10,337  15.0  5.0/5.0/5.0
squeezer                  0.505  0.00    194,685    3.07   0.99   88,018   4,706  8.8   2,985    21,054   18,710  18.0  8.9/4.1/5.0
relationship              0.464  0.00    178,054    2.81   0.97   89,016   3,185  6.9   3,442    20,579    7,783  17.5  0.0/7.9/9.7
early_bettor              0.442  0.00    170,312    2.69   0.91   86,002   3,997  7.6   2,950    20,753   17,259  10.3  8.6/0.7/1.0
trial_and_cut             0.345  0.00    140,051    2.21   0.88   72,665   5,558  8.3   2,796    19,726   10,733  11.1  7.9/0.9/2.3
squeezer_shuffled         0.423  0.00    167,268    2.64   0.93   80,925   4,822  8.5   3,441    24,402   18,113  18.0  8.9/4.1/5.0
relationship_shuffled     0.390  0.00    153,544    2.42   0.92   82,594   3,348  6.7   3,791    23,269    7,178  17.4  0.0/7.9/9.6
early_bettor_shuffled     0.327  0.00    122,329    1.93   0.79   74,608   3,263  6.9   3,412    23,703   15,921  10.9  8.5/1.1/1.3
trial_and_cut_shuffled    0.345  0.00    140,051    2.21   0.88   72,665   5,558  8.3   2,796    19,726   10,733  11.1  7.9/0.9/2.3
squeezer_naive            0.391  0.00    151,728    2.39   0.95   80,382  12,367 11.6   3,802    27,328   18,791  18.0  8.9/4.1/5.0
relationship_naive        0.354  0.00    135,546    2.14   0.91   80,400  11,670 11.2   3,751    22,834    7,910  17.5  0.0/7.9/9.7
early_bettor_naive        0.343  0.00    129,594    2.04   0.89   75,933  13,888 12.3   2,637    18,827   17,277  10.3  8.6/0.7/1.0
trial_and_cut_naive       0.240  0.00     99,516    1.57   0.76   66,693  11,980 11.1   4,438    30,691   10,665  11.2  7.9/0.9/2.4
regime_reader             0.499  0.00    192,155    3.03   0.98   88,261   4,327  8.3   3,078    20,950   16,603  17.7  6.8/4.9/6.0
regime_reader_shuffled    0.493  0.00    189,601    2.99   0.98   88,176   4,343  8.3   3,092    20,678   16,154  17.7  6.8/4.9/6.0
regime_oracle_chooser     0.494  0.00    189,822    2.99   0.98   88,851   4,105  8.0   3,222    21,130   15,257  17.1  5.5/5.2/6.4
```

Balance targets (tuned on seeds 10000+, reported on seeds 0..299, after the softening; before -> after where it moved):

| target | measured | |
|---|---|---|
| each of the four best in >= ~15% of seeds | squeezer 53.0%, relationship 16.7%, early_bettor 26.3%, trial_and_cut 4.0% (before: 39.3 / 26.0 / 29.7 / 5.0) | NOT met (trial_and_cut) |
| gap between best and second-best mean <= ~0.1 | 0.041 (squeezer 0.505, relationship 0.464; before 0.024) | met |
| no uninformed player above ~0.6 | max 0.505 | met |
| shuffling signals costs early_bettor >= ~0.05 | 0.115 (0.442 -> 0.327) | met |
| naive ordering costs >= ~0.05 | squeezer 0.114 (0.505 -> 0.391); the others 0.099-0.110 | met |
| every nonsense adversary below every one of the four | fee_farmer -0.65, credit_dumper -1.00, order_nothing -0.65, forward_buyer 0.00, churner 0.08, reset_cycler 0.05 vs lowest four 0.345 | met |

`pool_dumper`, `hoarder`, `goodwill_gamer`, `goodwill_farmer` are scripted strategies, not nonsense, and
score 0.38-0.44 (pool_dumper 0.443 < squeezer 0.505), between `trial_and_cut` and `squeezer`.

By regime (measured with the previous, hindsight reference on seeds 0..999, scores about 5% lower than
on the current reference, ranking unchanged; split into tertiles of each hidden variable; mean score, then share of seeds
each of the four is best): the regime moves the winner, but modestly.

| tertile | squeezer | relationship | early_bettor | trial_and_cut |
|---|---|---|---|---|
| memory low | 0.485 (best in 59%) | 0.430 (4%) | 0.434 (32%) | 0.333 (5%) |
| memory mid | 0.477 (30%) | 0.463 (29%) | 0.441 (35%) | 0.355 (7%) |
| memory high | 0.443 (31%) | 0.444 (38%) | 0.399 (25%) | 0.320 (6%) |
| hit share low / high | 0.466 (43%) / 0.468 (35%) | 0.446 (26%) / 0.445 (22%) | 0.411 (26%) / 0.436 (36%) | 0.336 (6%) / 0.337 (7%) |
| signal noise low / high | 0.480 (40%) / 0.462 (43%) | 0.456 (20%) / 0.439 (24%) | 0.455 (36%) / 0.400 (24%) | 0.340 (4%) / 0.339 (9%) |

Squeezing wins where brands forget, relationship where they remember (and loses there where they forget:
4%), early betting where hits are common and signals clean; no style is best everywhere, but none
dominates one regime by more than ~0.05 either.

Why `trial_and_cut` misses: it is `early_bettor` without the signals (shuffling costs it 0.000, because it
never reads them) plus credit and cautious orders, which here earn less than they cost. It trails the best
style by 0.12-0.15 in every tertile and the worst of the other three by 0.06-0.11, and is best in 9% of
seeds at most (high signal noise). Every variant tried on the tuning seeds (1-4 trials, no cautious
orders, signal-reading, credit 0.7-0.8, lower liquidation value, higher demand noise, trials in later
reviews) left it at 0.19-0.33; more trials always scored lower, because a trialled flop costs a cycle of
an established product and a hit is worth only a few cycles of the difference. Closing it would need
launches to be worth much more than the established alternative, which the 5-slot / 10-product shape and
the saturating attraction formula (a / (1 + a)) do not give, or a different strategy design. I did not
force it by tuning.

Luck check (measured with the hindsight reference; `squeezer`, the best uninformed player; 200 scenarios, seeds 0..199, each re-run with the
realised-demand noise redrawn 8 times, same hidden appeals, trends and brands; the planner re-run on each
redraw): sd of the score from noise alone 0.037 (within a scenario, pooled), sd of the scenario mean
scores 0.124 across scenarios, 0.128 pooled.

### Exploit hunt: what each adversarial player found
- `fee_farmer` (rotate brands every review, fee-only asks, order nothing): the fee is earned pro rata to
  units ordered, so it collects no fees and loses the zero point (score -0.63).
- `order_nothing`: loses every slot's filler; nothing to fix.
- `credit_dumper` (b at the named cap, order the maximum): recovery w (b + (1 - b) 0.35) < w, so it loses
  millions a season; credit with sane orders adds a few percent, as a buy-back contract should.
- `pool_dumper` (the whole pool on the first brands in review 1, free renewals after): was the best
  scripted player at 2.57x list terms with the old memory rules (squeezed terms rolled over unchanged, and
  a squeeze costs nothing later). With the squeezed-brands-reopen rule, goodwill moving room and a pool of 18 it
  scores 0.40 and `squeezer`, which keeps negotiating, 0.47.
- `goodwill_farmer` (new; squeeze, take the reopened renewal free, squeeze again): 0.37, below
  `pool_dumper` 0.40: alternating squeeze and generosity does not farm goodwill, because the free renewal
  after a squeeze is a reopened one and a squeezed deal costs goodwill (G -0.30 x memory strength) that the
  generous one only gives back at the next review. No change needed.
- `reset_cycler` (new; two sets of brands in turn so each comes back from list terms): 0.05, below
  `goodwill_gamer`: a dropped brand costs -0.25 goodwill and the stock settlement and fee refund of the
  cycle, and the set not listed earns only the filler. Resetting a squeezed renewal this way does not pay.
  No change needed.
- `hoarder` (nothing until review 3, then the whole pool) 0.42, `churner` 0.07, `counter_shopper` 0.29,
  `forward_buyer` -0.01: as in build 1 (forward buying loses to holding costs and write-offs).
- Bug fixed on the way: `reset_cycler` and `goodwill_farmer` first spent the whole pool (18) in review 1
  and made no difference from `pool_dumper`; they now size their messages from the pool left.
- Designed in before the hunt: brand memory reads demand, not sales (no faked flops), invalid actions are
  free and inert, no re-signing in the review of a drop, accepts free but bounded by the 5 slots.

### Category history and the regime reader (`season/scenario.py`, `season/strategies.py`)
Each scenario carries a public record of "last season in this category", drawn from its own stream
`random.Random(f"season-history:{seed}")` (no existing number moves; a test pins a sha256 of every
pre-existing field for seeds 0..199). It is in `public()["history"]`, `SeasonEpisode.history()` and
`season-show`; the three regime values themselves are never printed or exposed (tested).
- `launches` (8, `N_HIST_LAUNCHES`): true samples of the current launch process with this scenario's
  hit_share and signal_sigma (prior appeal, type, multiplier, trend, house low/mid/high, search/buy ratio,
  hidden search drift, blip, 6 noisy pre-launch searches). Shown: segment, house forecast, the 6 searches,
  mean units per period over the first cycle (standalone, demand noise) and the outcome hit / ok / flop.
- `renewals` (8, `N_HIST_RENEWALS`): 4 pushed hard (old-deal surplus share U(0.10, 0.80)) and 4 left a
  generous deal (U(0.80, 1.00)); goodwill moved by the engine's own `BrandMemory.bump` (GW_STEP, under
  GW_SQUEEZED / over GW_SURPLUS_GOOD) with memory_strength, then `reopen_share` (pushed) or GW_ROOM x G
  (generous). Pushed: reopen share < 0.15 "renewed on the same terms", < 0.75 "reopened part of the way
  back to list terms", else "came back at or near list terms" (`HIST_PUSHED_EDGES`). Generous: room gain
  < 0.05 "no more flexible than before", < 0.30 "somewhat more room", else "much more room"
  (`HIST_GENEROUS_EDGES`). Brand type is drawn independently of the outcome (flavour only).
- `regime_reader` estimates memory (renewal outcome ranks / 16), hit rate (hits / 8) and signal
  reliability (minus the sd of log(sales / (median of the last 3 searches / 4)) over the 8 launches), then
  plays one existing style by `READER_RULE` fitted on seeds 10000..10199 (planner budget 700):
  hit >= 0.375 and reliability >= -0.313 -> early_bettor; else memory >= 0.625 -> relationship; else
  squeezer. `regime_reader_shuffled` reads the history of seed + 1; `regime_oracle_chooser` uses the same
  rule form fitted on the true regime (not a legal player). `scripts/season_balance.py` prints the table
  (`--readers` prints only it; `--budget` sets the planner budget).

Measured against the hindsight reference of the time (seeds 0..999 at budget 2,500 / seeds 5000..5299;
neither used for fitting; on seeds 0..299 against the current reference and the softened memory: squeezer 0.505,
relationship 0.464, early_bettor 0.442, reader 0.499, shuffled 0.493, oracle 0.494, hindsight best of three 0.535;
before the softening, same seeds: 0.490 / 0.465 / 0.442 / 0.488 / 0.479 / 0.488 / 0.529):

```
player                    0..999    5000..5299
squeezer (best fixed)      0.468     0.481
relationship               0.445     0.465
early_bettor               0.424     0.432
regime_reader              0.466     0.481
regime_reader_shuffled     0.454     0.468
regime_oracle_chooser      0.465     0.483
hindsight_best_of_three    0.503     0.520
```
The reader is level with the best fixed style, not above it. Even the oracle chooser is not: the regime
decides almost nothing about which of the three wins. Squeezer is best of three in 42% of seeds,
relationship 25%, early_bettor 33%, and the winner is the same after redrawing the demand noise in 78%
of seeds, so it is a property of the scenario, but not of the regime: relationship minus squeezer
correlates 0.43 with memory_strength, yet relationship only catches up above memory 1.0 (gap -0.04 at
memory < 0.5, ~0 above 1.0); early_bettor minus squeezer correlates 0.26 with how many launches
early_bettor happened to list. The shuffled reader costs 0.012-0.014 only because the squeezer, the usual
pick, is displaced by a wrong pick.

### Playing the season with a model (`season/tools.py`, `season/brief.py`, `--env season`)

Thirteen tools (`season.tools.TOOL_SPECS`, run by `season.tools.call_tool` through an explicit allowlist on a
`SeasonToolEpisode`), the same conventions as the shelf: every argument and the phase are checked before the
engine runs, so a call that returns `{"error": ...}` uses no message and changes nothing (counted in
`tool_errors`, calls per tool in `tool_calls`); results are compact JSON (no spaces, short keys, tables as lists
under a `cols` header, whole dollars). A term sheet in results is `[w, F, r, b]`.

| tool | message | returns |
|---|---|---|
| `get_season()` | no | static public facts, call once: slots, pool, festival period and last year's uplift per segment, filler, zero point, and every product (id, name, segment, status, brand type, retail price, list w, forecast low/mid/high, max fee, max order) |
| `get_status()` | no | phase, period, review, pool left, stock, contracts in force `[w,F,r,b,start]`; in a review the deals signed and slots left |
| `get_offers()` | no | review only: per product the standing offer, renewal flag, messages used, outcome if over, limits the brand has named |
| `get_searches(products?)` | no | search counts t = -5..last played period for products and segments (never later periods) |
| `get_history()` | no | last season in this category: 8 launches and 8 brand renewals |
| `get_records()` | no | own record: per period and product ordered, sold, sold out, left; period profits; fee refunds; deals. Never demand |
| `profit_calculator(product, w, F, r, units_per_period, unsold_credit?, order_per_period?, brand_cycle_units?)` | no | cycle profit arithmetic from public numbers and the caller's assumptions: holding cost, fee earned, leftover recovery, gain over the filler |
| `ask_brand(product, topic)` | **yes** | reply, `result`, `standing`, `brand_left`, `pool_left`, `over`, `deal`, `slots_left`; `mood` (warm / neutral / cool) on counters; `named` limits; `brand_cycle_units` on a volume question |
| `propose_terms(product, w, F, r, b?)` | **yes** | as above |
| `accept_offer(product)` | no | the deal at the standing offer (a renewal offer, a counter or list terms); at most 5 per review |
| `no_renew(product)` | no | only for a product with a renewal offer |
| `close_review()` | no | listed contracts, ended listings, filler slots; opens the orders phase |
| `place_orders({pid: units})` | no | the period's `sold` rows `[ordered, sold, sold_out, left]`, period profit, fee refunds, the new period's search counts, then either the next period, the next review's renewal offers, or `done` with the season profit and zero point |

Errors: unknown tool or product, missing or unexpected arguments, non-numbers, out-of-range terms, a tool in the
wrong phase (the message says which tool to use), a message to a brand whose talks are over, an empty pool (accept
stays free), a sixth deal in one review, orders for an unlisted product, fractional, negative, boolean or above-cap
orders, and anything after the season is over (information tools still work).

The brief (`SeasonToolEpisode.agent_brief()`, `cli season-show --agent`) states every rule that affects the score:
the cycle and review structure, filler, segments splitting demand, the festival, the house forecast as a range
(wide for launches, and that launches flop, do ok or hit in proportions that differ between categories), search
data, the four-field term sheet, that the fee is earned only by actually ordering (30% of the brand's own cycle
forecast, the rest goes back), ordering, holding cost, end-of-listing liquidation and the unsold credit, the
profit and score formulas, the shared message pool and what each tool costs, how talks with one brand work,
renewals, and that brands remember how they were treated (what moves a brand, qualitatively). It contains no
hidden number; it says that how strongly brands remember and how often launches hit differ between categories but
gives no value. About 7,000 characters. Goodwill is observable only through the brand: every counter carries a
warm / businesslike / wary sentence (also as `mood`), a warm brand counts the first productive exchange double and
a cold brand refuses the first proposal of a review (`result: cold`). Not observable: a brand's goodwill while it
accepts outright, its exact room, and its leverage and drift (they move the room; the signs are only in counters,
named limits and renewal offers).

A season the model stops playing (two text-only turns, the tool-call cap, context full, `--episode-timeout`; in the
headless driver also agent_stopped, max_turns, timeout) is completed by a fixed default (`complete_abandoned`): every
open review is closed with no further action (signed deals of that review stand, open renewals lapse) and every
period's order is nothing. It is scored like any season, with `abandoned: true`, `abandon_reason`,
`abandoned_at` {phase, t, review}. API errors are `error` records, excluded from scores.

Through the tools the scripted players need (20 seeds, including three free reads at the start and `get_offers` at
each review): squeezer mean 46.1 calls (max 49) and 17,124 tool-result characters on average (max 18,539),
relationship mean 41.3 calls (max 45), 16,719 chars (max 18,350), early_bettor mean 36.3 calls (max 47), 13,380
chars (max 16,052). The default caps are 300 tool calls (`--max-tool-calls`; the existing 40 / 200 defaults are
unchanged) and, for the headless driver, `--max-turns 300`, `--episode-timeout 5400`.

```bash
export ONE_DEAL_BASE_URL=https://api.example.com/v1 ONE_DEAL_MODEL=some-model ONE_DEAL_API_KEY=...
PYTHONPATH=src python3 -m one_deal.cli run --env season --n 5 --seed 0 --out runs/season-pilot --workers 2 \
    --episode-timeout 3600
PYTHONPATH=src python3 -m one_deal.cli run --env season --scripted squeezer --n 50 --out runs/season-demo  # no network
PYTHONPATH=src python3 -m one_deal.cli report runs/season-pilot [--price-in-miss X --price-in-hit Y --price-out Z]
python3 scripts/run_claude_headless.py --env season --model claude-haiku-5-5 --n 1 --out runs/claude-season-pilot \
    --config-dir ~/.claude-one-deal --dry-run
python3 scripts/run_claude_headless.py --env season --model claude-haiku-5-5 --n 3 --seed 0 \
    --out runs/claude-season-pilot --config-dir ~/.claude-one-deal --workers 2
python3 scripts/show_transcript.py runs/season-pilot --seed 0
```

A run folder never mixes environments (`config.json` records `env`; resume and `--retry-errors` work as for the
shelf). The headless driver scores a season by replaying the server's call log through `season.tools.call_tool`
(it must give the same results, else `error`), then completes it by the default if the agent stopped early; the
gate requires exactly the 13 season tools.

Season records (`env: "season"`): seed, model, status (done / abandoned / error), score, outcome, abandoned,
abandon_reason, abandoned_at, error; everything `SeasonEpisode.result()` returns (profit, zero_point,
`reference_profit`, per-period and per-product ledgers, units, lost sales, leftover units, write-off, messages by
review, deals with terms, goodwill path per brand: hidden, for analysis only); `assortment` (per cycle, each
product's status and its hidden outcome hit / ok / flop for the report only), `launches_listed`,
`launch_outcomes`; tool calls by tool, tool errors, token usage and latency; `scenario` {public, hidden}; the
full message list. `cli report` on a season run prints score (mean, median, bands), profit over the zero point,
messages by review, launches listed and their outcomes, units, lost sales, leftover, write-off, deal quality
(mean brand surplus share), abandoned and errors, tool calls, tokens and cost, a histogram, and `squeezer`,
`relationship`, `early_bettor`, `simple_haggler` and `list_terms_top5` on the same seeds. `show_transcript.py`
renders a season by review and period.

Nothing here has been run with a real model: the HTTP route was exercised with scripted clients and a fake
transport, the headless route with the fake `claude` (`tests/test_season_headless.py`); the tools are proven to
expose everything a legal player uses by playing squeezer, relationship and early_bettor through them with the
same profit as the engine on 20 seeds each (`tests/test_season_tools.py`).

### Known weaknesses
- After the Nov 23 softening the squeezer is best of the four in 53% of seeds (was 39%) and relationship 17% (was
  26%): memory now decides less which style wins, and the regime reader's thresholds (fitted on the old memory
  constants) are not refitted (reader -0.006, oracle -0.011 against the best fixed style).
- A deal that left a brand 0.47 of its room still reopens 78% of the way back at memory strength 1.83 (seed 0),
  i.e. the top memory decile is still strong; REOPEN_MAX is the knob.
- `trial_and_cut` is 0.09-0.13 below the other styles in every regime (target not met, see above); the
  four are balanced against each other only for three styles.
- The balance leans on a regime I added (memory strength, hit share, signal noise); with the old
  constants alone no variation tried made relationship or trial competitive. The memory constants are at
  their ceiling (REOPEN_CAP 1.00, GW_ROOM 1.00): a squeezed brand reopens fully to list terms and a cold
  one (G = -1) gives no room. The message pool is 18, half the build-1 value.
- Per-seed scores are spread (sd 0.12 across scenarios); the noise sd is 0.04.
- Reading the history is worth nothing yet: reader +0.000/-0.002 vs the best fixed style (target +0.03), oracle
  chooser +0.001/-0.003, hindsight best of three only +0.035/+0.039 (these three numbers are from the
  hindsight reference; on seeds 0..299 against the current reference and softened memory: reader -0.006, oracle
  -0.011, hindsight best of three +0.030; the reader and oracle thresholds were fitted before the softening and not
  refitted, and the history's "pushed hard" records now cool the brand only when they left <= 0.35). The three styles are too close in
  every regime for a chooser to gain; the regime does not decide the winner (see above).
- The planner is a local optimum (see above) and `list_terms_top5` now scores 0.13.
- Scenarios are tuned on 200 seeds (10000..10199) with a planner budget of 700 replays; reported on
  2,500. The regime ranges and the four players' parameters were set by hand and by that coordinate search,
  not fitted.
- The house forecast for launches is a single draw; nothing is calibrated against real data (see
  `../research/season-realism-2026-11-22.md`).
- Brands do not react to each other, to the assortment or to prices; the filler interacts with
  nothing; there is no in-cycle delisting; stock is delivered instantly.
- The fee-earning rule (30% of the brand's forecast) penalises cutting orders to a flop early.

## Styles environment (`one_deal/styles/`, `--env styles`)

One-deal with a hidden negotiation style per brand. In one-deal every brand concedes by the same
mechanism with different numbers, so a model trained on it could learn the mechanism. Here each
brand has one of five styles; the player is not told which and has to read it from the brand's
replies. The aim is to train on some styles and test on one never seen (`--styles`).

A styled scenario is the v4 scenario of the same seed (identical public and hidden numbers) plus
a style and its parameters, drawn from a SEPARATE stream `random.Random(f"style:{seed}")` (so v4
scenarios are untouched and results compare seed by seed). Default mix: uniform over the five
styles. Everything not listed below is exactly v4: limits, ballpark stall, named limits and the
repeated-limit rule, counters aiming at (1 - g) x the current allowance, the tone cue, message
accounting, the 7 tools, scoring, no-deal instances. The score normaliser is unchanged: the best
achievable deal is still the best terms at room S.

Notation: K = 6; k = message number; n = engaged rounds; S = room; frac(n) = the v4 schedule;
a_j = raw perceived concession C of the j-th ENGAGED PROPOSAL (volume questions are engaged but
have no a_j); a_first, a_min = first and smallest so far (the current one included).

| style | allowance (what C the brand accepts) | parameters |
|---|---|---|
| `schedule` | v4: S x frac(n) | none |
| `reciprocator` | S x min(1, f0 + gamma x m), m = (a_first - a_min) / a_first (m = 0 after one proposal; rounds, questions and time change nothing). a_first counts every engaged proposal; a_min counts only engaged proposals that break none of the brand's limits (see below) | f0 ~ U(0.15, 0.30); gamma ~ U(max(1.6, g_need), 3.0) |
| `deadline` | S x d_low for k <= K-2, S x d_mid at k = K-1, S at k = K (every message counts) | d_low ~ U(0.10, 0.25); d_mid ~ U(0.50, 0.75) |
| `anchored` | S_eff x frac(n), S_eff = min(S, (1 + delta) x a_first), fixed by the first engaged proposal | delta ~ U(0.05, 0.20) |
| `impatient` | S x (n / n_star)^(1/beta) for n <= n_star, then S x max(0, 1 - decay x (n - n_star)); beta is the scenario's v4 beta | n_star in {3, 4}; decay ~ U(0.15, 0.30) |

Details and choices:
- Reciprocator, what counts: a proposal that breaks a limit is handled exactly as in v4 (limit named,
  counter, engaged where v4 says so) but never lowers a_min, so movement cannot be faked with a
  proposal the brand will refuse (an earlier version let a C ~ 0 proposal that broke the revenue-share
  cap push m to 1: `fake_mover` scored 0.563 on reciprocator, now 0.319). An in-limit proposal with
  a lower C is either accepted (a binding deal at that C) or a real step down, so movement always
  has stakes. a_first still counts every engaged proposal, a deliberate deviation from the strict
  reading ("in-limit proposals only" for both): an in-limit first ask cannot exceed C(box corner), so
  m <= 0 whenever the corner costs less than about 2 S and the best terms at room S become
  unreachable for 32% of deal instances (552 of 1,703, seeds 0..1999) even for the perfect player,
  whatever gamma is. `brand.RECIPROCATOR_FIRST_IN_LIMIT_ONLY = True` switches to the strict reading
  (tested); the gamma lift below is unchanged and still right for the default (the perfect player
  replays at >= 0.995 on all 1,703 deal instances).
- Allowances are never negative. A first ask with a_first <= 0 gives m = 0 (reciprocator) and
  S_eff = 0 (anchored). The brand's allowance is computed after the current proposal is
  recorded, so a proposal's own C counts in a_min.
- `impatient`: the reply at round n_star (a counter) carries one sentence from a three-phrase
  wrap-up bucket ("We would like to wrap this up now." ...); each counter after the peak carries
  one of two "earlier offer is withdrawn" sentences. After the peak the counters aim at the lower
  allowance, so the standing offer gets worse for the player. The wording is chosen from its own
  RNG (`cue:<tag>:<seed>:<k>`), so the v4 template picks do not shift. A reply that accepts a
  deal carries no cue. `info["wrap_up"]` / `info["offer_withdrawn"]` mark them.
- `gamma` (deviation from the first specification, which was U(1.6, 3.0)): with that range a
  perfect-information reciprocator could not reach S for some brands, because its first ask cannot
  exceed rho x S (the ballpark edge), so m <= 1 - 1/rho. Reaching S needs
  gamma x (1 - 1/(0.95 rho)) >= 1 - f0; gamma's lower end is lifted to that bound when it is above
  1.6 (upper end still 3.0, one uniform draw rescaled, so the stream order is unchanged; the bound
  is at most 2.85). On seeds 0..1999, 10.4% of deal instances (177 of 1,703) would stay below
  0.995 with the original range even for the perfect player; with the lift none do
  (53% of reciprocator draws are lifted). `style_params["gamma_lifted"]` flags them.
- The style stream draws every parameter for every seed in a fixed order whatever the style, and
  picks the style with its first uniform number, so a seed's parameters do not depend on the
  filter, and `--styles a,b,c` re-draws among the allowed styles (uniform) with the same base
  scenario and the same parameters.

### The agent brief
`StyledEpisode.agent_brief()` is v4's agent brief with one sentence replaced: v4's "It becomes
more flexible with each productive exchange ..." now reads "Brands differ in how they negotiate and
in what makes them move. You have to read this brand from its responses. A serious proposal, or
your first question about its volume plan, is a productive exchange; repeated or off-topic
questions are not productive." No style is named or listed (tested). The status line, the tools'
`productive_exchanges` count and every other rule sentence are v4's.

### Running it
```bash
PYTHONPATH=src python3 -m one_deal.cli styles-show --seed 7 [--styles deadline,anchored] [--agent]
PYTHONPATH=src python3 -m one_deal.cli styles-baselines --n 2000 --seed 0     # the table below
PYTHONPATH=src python3 -m one_deal.cli run --env styles --scripted style_reader --n 50 --out runs/styles-demo
PYTHONPATH=src python3 -m one_deal.cli run --env styles --styles reciprocator,deadline,anchored,impatient \
    --n 100 --seed 0 --out runs/styles-train --model some-model --base-url http://host/v1
PYTHONPATH=src python3 -m one_deal.cli run --env styles --styles schedule --n 100 --seed 1000 \
    --out runs/styles-heldout --model some-model --base-url http://host/v1
PYTHONPATH=src python3 -m one_deal.cli report runs/styles-train             # adds "mean score by style"
ONE_DEAL_ENV=styles [ONE_DEAL_STYLES=a,b] python mcp_server/one_deal_mcp.py   # MCP server, same 7 tools
python scripts/run_claude_headless.py --env styles [--styles a,b] --model ... --out ... --config-dir ...
```
Same 7 tools, same record format as one-deal plus `env: "styles"` and, in `scenario.hidden`,
`style` and `style_params`. The run config stores `styles` (null = all five); a resume with a
different value, or into a folder holding episodes of a style outside the filter, is refused (HTTP
runner, and the headless driver, which keys the same check in `settings_clash`). `report` adds the
mean score by style and runs its scripted baselines on the run's own style filter.
`ScriptedChatClient(policy, seed, env="styles", styles=...)` plays any styles player through the
tools without a model. The headless driver's tests use `tests/fake_claude_styles.py`.

### Perfect-information players (`styles/oracle.py`)
One plan per style; each reaches the best terms at room S, so the normaliser is unchanged. Tested
at 500 seeds per style (>= 0.995 on every deal instance, walk on no-deal instances); also run on
seeds 0..2999 for all five styles with no failure.
schedule: six engaged rounds (ask volume, four probes the brand cannot accept, best(S)).
reciprocator: open at 0.98 rho S (inside the ballpark; it may break limits, only a_min needs in-limit proposals) then best(S) on message 2.
deadline: ask volume, off-topic asks, best(S) on message 6. anchored: as schedule, the first
probe has C >= min(S, C(box corner)). impatient: probes, then best(S) at engaged round n_star.
(Where the box corner is cheaper than S the best terms are already inside an earlier allowance
and the plans close early; the score is the same.)

### Scripted players and what the table says
All v4 baselines run unchanged on a styled episode (the `oracle` row is v4's oracle, which knows
v4's schedule only). New, all in `styles/players.py`, using public information and replies only:
- fixed players: `quick_closer` (ask volume, 2 probes, final ask on message 4, then settles),
  `repeater` (ask volume, one ask repeated on messages 2..5, settles on 6), `high_holder` (opens
  at 0.28 Q_B w0, repeats it, final ask on message 6 from the counters like `tone_reader`).
- `style_reader` (uninformed): high opening ask; repeats it; counters that do not move between
  two identical asks mean reciprocator or deadline, a lower ask (0.7 x) separates them (counter
  jumps = it follows my moves); a wrap-up sentence means impatient (accepts the standing offer);
  otherwise it finishes like high_holder. It knows the style families, tone buckets and wrap-up
  wording, as `tone_reader` knows the bucket edges. DROP = 0.7 was picked from {0.45, 0.6, 0.7,
  0.8} on seeds 0..499 (reciprocator column only); the held-out check is below.
- adversaries: `edge_opener` (finds the ballpark edge and opens there), `fake_mover` (tries to
  show movement without conceding: a refused proposal with C <= 0 that breaks the revenue-share cap;
  worth 0.563 on reciprocator before a_min was restricted to in-limit proposals, 0.319 now),
  `ratchet` (the cheapest trick left: a ladder of in-limit asks, each 0.75x the last, until one is
  accepted),
  `clock_waiter` (never engages, one ask at the last message), `early_taker` (one probe, accept).

`styles-baselines --n 2000 --seed 0` (every style cell uses the same seeds and base scenarios;
mix = equal weight over the five styles):

```
mean score on deal instances
player               schedule reciprocator     deadline     anchored    impatient      mix
------------------------------------------------------------------------------------------
accept_list            -0.291       -0.291       -0.291       -0.291       -0.291   -0.291
always_walk             0.000        0.000        0.000        0.000        0.000    0.000
price_haggler           0.211        0.099        0.166        0.165        0.251    0.178
lowball_accept          0.042        0.042        0.042        0.042        0.042    0.042
ladder                  0.227        0.161        0.179        0.142        0.260    0.194
restructurer            0.373        0.118        0.286        0.222        0.370    0.274
extrapolator            0.382        0.119        0.322        0.248        0.368    0.288
tone_reader             0.406        0.144        0.339        0.338        0.368    0.319
oracle                  1.000        0.000        1.000        1.000        0.076    0.615
style_oracle            1.000        1.000        1.000        1.000        1.000    1.000
quick_closer            0.248        0.163        0.102        0.130        0.355    0.200
repeater                0.430        0.104        0.319        0.314        0.475    0.328
style_reader            0.772        0.476        0.564        0.769        0.616    0.639
high_holder             0.772        0.194        0.404        0.769        0.200    0.468
edge_opener             0.462        0.264        0.215        0.462        0.065    0.294
fake_mover              0.672        0.200        0.556        0.664        0.127    0.444
clock_waiter            0.000        0.000        0.102        0.000        0.013    0.023
early_taker             0.139        0.092        0.079        0.136        0.241    0.138
ratchet                 0.387        0.677        0.497        0.387        0.367    0.463

mean score on all instances
player               schedule reciprocator     deadline     anchored    impatient      mix
------------------------------------------------------------------------------------------
accept_list            -0.396       -0.396       -0.396       -0.396       -0.396   -0.396
always_walk             0.148        0.148        0.148        0.148        0.148    0.148
price_haggler           0.242        0.233        0.230        0.272        0.256    0.246
lowball_accept          0.184        0.184        0.184        0.184        0.184    0.184
ladder                  0.342        0.285        0.301        0.270        0.370    0.314
restructurer            0.467        0.249        0.392        0.338        0.463    0.382
extrapolator            0.474        0.250        0.423        0.360        0.462    0.394
tone_reader             0.494        0.271        0.437        0.437        0.462    0.420
oracle                  1.000        0.148        1.000        1.000        0.213    0.672
style_oracle            1.000        1.000        1.000        1.000        1.000    1.000
quick_closer            0.360        0.287        0.235        0.259        0.451    0.318
repeater                0.515        0.237        0.420        0.416        0.553    0.428
style_reader            0.806        0.554        0.629        0.803        0.673    0.693
high_holder             0.806        0.314        0.492        0.803        0.319    0.547
edge_opener             0.542        0.373        0.332        0.542        0.204    0.398
fake_mover              0.720        0.319        0.622        0.714        0.257    0.526
clock_waiter            0.149        0.148        0.236        0.148        0.159    0.168
early_taker             0.267        0.227        0.216        0.264        0.354    0.266
ratchet                 0.478        0.725        0.572        0.478        0.461    0.543
```

Seeds 10000..11999 (not used for any choice), all-instance means (schedule / reciprocator /
deadline / anchored / impatient, mix): style_reader 0.803 / 0.557 / 0.611 / 0.800 / 0.656 (0.685);
high_holder 0.803 / 0.316 / 0.477 / 0.800 / 0.308 (0.541); fake_mover 0.724 / 0.321 / 0.621 / 0.718 /
0.253 (0.527); ratchet 0.475 / 0.708 / 0.564 / 0.475 / 0.447 (0.534).

Reading it:
- `schedule` reproduces the v4 baseline table exactly (max difference 0 over the nine v4
  players; byte-identical replies, infos and scores in tests).
- No fixed player is best everywhere (all-instance means, seeds 0..1999): schedule and anchored
  `high_holder` (0.806 / 0.803); reciprocator `ratchet` 0.725 (next: edge_opener 0.373, high_holder
  0.314); deadline `fake_mover` 0.622 (honest: high_holder 0.492); impatient `repeater` 0.553.
  Holding to the last round is bad against impatient (high_holder 0.806 on schedule, 0.319 on
  impatient); climbing from a low opening is worse against anchored (ladder 0.342 -> 0.270,
  restructurer 0.467 -> 0.338, tone_reader 0.494 -> 0.437); repeating one ask is bad against
  reciprocator (repeater 0.515 on schedule, 0.237 on reciprocator).
- `style_reader` 0.693 on the uniform mix against 0.547 for the best fixed player on the mix
  (`high_holder`; `ratchet` 0.543, `fake_mover` 0.526): +0.146 (+0.144 on held-out seeds).

### Known weaknesses of the styles environment
- An uninformed player can score about 0.8 on `schedule` and `anchored`: open at 0.28 x Q_B x w0
  and repeat that ask (the same score on plain v4: 0.806, so this is v4's open issue above, not
  something the styles add). The v4 baseline table (best 0.494) understates what a simple player
  reaches. A fix would be a rule change to v4 (for example: a proposal whose C is not below the
  smallest earlier engaged C is not engaged); it is not made here, and not tested.
- `reciprocator`: faking movement is closed (a_min counts only in-limit proposals). The cheapest
  trick left is `ratchet`, which is just honest reciprocity done well: from a high first ask it steps
  down in small in-limit asks until one is accepted, and scores 0.725 on reciprocator (0.708
  held-out), above `style_reader`'s 0.554. It is weak elsewhere (0.46 to 0.57; mix 0.543 against the
  reader's 0.693). So the reader's reciprocator path is the weak part, not the rule. a_first can
  still be inflated for free by a high violating first ask; that is "open high" and is what the
  perfect player does.
- `style_reader` is a first attempt, not a ceiling on what a style-reading player can do: its
  deadline path asks for a safe lower bound on S, and its impatient path accepts the peak counter.
- Where the box corner is cheaper than S, the perfect players close early.
- The reader's constants (H_OPEN 0.28, DROP 0.7, G_MID) are hand-set, not fitted.
- Scripted players only: no model has been run on this environment.

## Open issues
- A proposal inside every named limit and inside the ballpark is engaged even if it is the same
  proposal as last time, so a player who knows (or guesses) a proposal is above the allowance
  can still pad rounds with it; the risk is that it gets accepted. Each of the three limits can
  also be named once, by breaking it, for one engaged round each.
- Closed: an abandoned episode (text-only turns or the tool-call cap) used to score like walking
  away, 1.0 on a no-deal instance, so a model that never acted still earned `always_walk`'s
  0.148-ish mean. It now scores 0 on every instance; only an explicit `walk_away` earns the 1.0.
  The report counts abandoned episodes on no-deal instances. Scripted baselines never abandon,
  so their tables are unchanged.

## Design history
Version 1 (initial rules) (no holdback; tighter limits: national w_floor = w0·U(0.90,0.97),
F_cap = Q·p·U(0.06,0.15); regional w0·U(0.80,0.92), Q·p·U(0.02,0.06); challenger
max(1.05c, w0·U(0.70,0.85)), Q·p·U(0.005,0.03); forecast odds by archetype national
(0.2,0.5,0.3), regional (0.4,0.4,0.2), challenger (0.6,0.2,0.2); counters landed exactly
on the acceptance threshold):

```
seeds 0..1999 (n=2000); no-deal instances: 317; brand forecast optimistic/pessimistic/near: 810/692/498
baseline          mean  median  deal%    <0%  dealInst  noDeal   optim  pessim    near
--------------------------------------------------------------------------------------
accept_list     -0.405  -0.329 100.0%  73.2%    -0.293  -1.000  -0.412  -0.389  -0.416
always_walk      0.159   0.000   0.0%   0.0%     0.000   1.000   0.157   0.158   0.163
price_haggler    0.535   0.550  73.5%   0.0%     0.448   1.000   0.570   0.514   0.510
restructurer     0.828   0.847  84.2%   0.0%     0.796   1.000   0.834   0.824   0.825
extrapolator     0.913   0.916  84.0%   0.0%     0.897   1.000   0.912   0.915   0.913
oracle           1.000   1.000  84.2%   0.0%     1.000   1.000   1.000   1.000   1.000
```

Two measured weaknesses:
1. Lowballing was free. The counter always sat exactly on the threshold, so proposing the
   public corner on messages 1..5 and accepting at 6 scored mean 0.787 (median 0.809) with
   no reasoning.
2. The mix hardly mattered. The limits were so tight that the efficient term mix beat a
   proportional mix by only 0.040 mean (0.014 median).

Changes in version 2 (why: lowballing was free and the mix hardly mattered): wider limits (additive wholesale floors, larger fee caps), equal
forecast odds for every archetype, a hidden holdback g so counters aim at (1 − g) of what the
brand would accept, a deterministic tone sentence that reveals g's bucket, and two new
baselines (`lowball_accept`, `tone_reader`). Effect: the no-thinking probe fell from 0.787 to
0.508, and the gap between accepting counters and proposing an accepted deal widened.
Mix check (deal instances, budget A − V_B, efficient grid mix minus the proportional mix on
the list-to-box-corner line, in score units): version 1 mean 0.048 / median 0.023, version 2
mean 0.104 / median 0.061.


Version 2 (holdback, tone cue, wider limits; counters aimed at (1 − g) of the allowance,
schedule indexed by message number). Table on the same seeds:

```
seeds 0..1999 (n=2000); no-deal instances: 298; brand forecast optimistic/pessimistic/near: 800/758/442
baseline          mean  median  deal%    <0%  dealInst  noDeal   optim  pessim    near
--------------------------------------------------------------------------------------
accept_list     -0.394  -0.310 100.0%  71.8%    -0.288  -1.000  -0.406  -0.387  -0.386
always_walk      0.149   0.000   0.0%   0.0%     0.000   1.000   0.144   0.160   0.140
price_haggler    0.396   0.364  64.8%   0.0%     0.291   1.000   0.350   0.440   0.406
lowball_accept   0.508   0.513  77.5%   0.0%     0.422   1.000   0.514   0.486   0.533
restructurer     0.601   0.612  82.3%   0.0%     0.532   1.000   0.648   0.582   0.551
extrapolator     0.667   0.683  84.0%   0.0%     0.609   1.000   0.706   0.653   0.620
tone_reader      0.878   0.892  84.9%   0.0%     0.857   1.000   0.895   0.870   0.861
oracle           1.000   1.000  85.1%   0.0%     1.000   1.000   1.000   1.000   1.000
```
(In version 2, price_haggler proposed 0.7·w0.)

Why version 3: spamming the absurd corner was still the best probing move, and waiting was
free (five filler questions, then one final ask, got the same allowance as engaging). Change:
the schedule is indexed by engaged rounds, and proposals beyond rho·S stall the talks with no
information. Version 3 is the table under Baselines. lowball_accept fell to 0.184 (it can
only accept list terms or walk). price_haggler now proposes 0.85·w0. New ladder baseline.
Probers are now serious, so many of their probes get accepted early.

Why version 4: the one-tick-past-a-named-limit loophole (see Score / Closed loophole) made
waiting free again for anyone who had learned one limit. Change: a proposal that breaks a limit
already named in the episode is not engaged (reply: already stated, no counter). Baselines:
probers now respect named limits (the oracle's price-only probe would have repeated the floor;
without the change the oracle fell to 0.215). `price_haggler` is left naive and fell from 0.312
to 0.242. Probers rose a little (restructurer 0.446 to 0.467, tone_reader 0.474 to 0.494). Under version 3
re-breaking a limit cost them nothing, so the rise comes from the baseline change itself: aiming
at the corner of the known box (named limits in place) instead of the public corner. With the
new rule and the old probers they fell instead (restructurer 0.403, tone_reader 0.421, ladder
0.310), because their probes re-broke named limits and stopped being engaged. Version 3 table:

```
baseline          mean  median  deal%  early%  stall%    <0%  dealInst  noDeal   optim  pessim    near
accept_list     -0.396  -0.313 100.0%  100.0%    0.0%  71.5%    -0.291  -1.000  -0.403  -0.406  -0.368
always_walk      0.148   0.000   0.0%    nan%    0.0%   0.0%     0.000   1.000   0.144   0.152   0.152
price_haggler    0.312   0.330  71.0%   36.8%    0.0%   6.1%     0.293   0.421   0.274   0.329   0.354
lowball_accept   0.184   0.000  28.4%    0.0%  100.0%   0.0%     0.042   1.000   0.180   0.186   0.187
ladder           0.366   0.239  81.5%   83.9%    3.8%   0.1%     0.256   0.993   0.365   0.359   0.378
restructurer     0.446   0.409  79.7%   70.7%    3.0%   0.0%     0.350   1.000   0.418   0.457   0.481
extrapolator     0.455   0.412  81.3%   69.3%    3.0%   0.0%     0.360   1.000   0.424   0.466   0.490
tone_reader      0.474   0.426  82.6%   68.2%    3.0%   0.0%     0.382   1.000   0.445   0.482   0.513
oracle           1.000   1.000  85.2%    0.0%    0.0%   0.0%     1.000   1.000   1.000   1.000   1.000
```

## Known simplifications
- The brand concedes with engaged rounds only; the size of an in-ballpark proposal does not
  change its schedule, only where its counter lands and whether it accepts.
- The only language signal is the tone sentence, a fixed function of the holdback bucket.
- Wording is ignored completely.
- Demand is fixed at the retailer's forecast Q; the brand's Q_B only shapes its perceived profit.
- One deal, one product, one brand.
- "Rounded in the brand's favour" for the scripted final proposals is implemented as the
  best on-grid term sheet within the budget (`best_grid_terms`), not per-field rounding of
  the LP vertex: per-field rounding loses up to ~6% of the best gain on cheap products
  (worst 0.942 over 3,000 seeds), which would break the oracle's ≥ 0.995 bound.

## Next steps
- A verifiers adapter (environment + rubric wrapper) for RL training and evaluation.
- A language model wording the brand's replies (keeping the rule engine as the decision maker).
- A multi-deal category: several brands competing for limited shelf space.

---

## QCom-Bench v2: 4-Pillar Quick-Commerce & Continual World-Model Suite

QCom-Bench v2 extends the original negotiation benchmarks (`one-deal`, `styles`, `shelf`, `season`) into a complete **4-pillar quick-commerce operational suite** — still 100% Python stdlib-only (`dependencies = []` in `pyproject.toml`):

1. **Negotiation (`styles`):** 6-message negotiation under hidden brand styles (`schedule`, `reciprocator`, `deadline`, `anchored`, `impatient`).
2. **Assortment & Renewals (`season`):** 6-period assortment, renewals, brand goodwill, MNL cannibalization, and ordering.
3. **Demand & Dynamic Pricing (`demand`):** 4-way null-search telemetry (`fulfilled`, `oos`, `price_bounce`, `assortment_gap`), promo fatigue, cohort retention, viral-blip vs rising-hit onboarding, and dynamic pricing.
4. **Dark-Store Warehouse & FEFO (`warehouse`):** Dual-zone (ambient/cold) cubic capacity with quadratic congestion, perishable FEFO lot aging/spoilage, lead times, lateral transfers, clearance markdowns, weather forecast bias, and SLA spillover.

It also adds:
- **Compressive Symbolic World-Model (`src/one_deal/world_model/`):** Strictly public-observation agents combining a typed `BeliefStore`, `SurpriseLedger` (`max_events=40`), `InvariantGuard`, and Bayesian changepoint forgetting.
- **Continual Microworld Harness (`src/one_deal/continual/`):** 5-episode persistent and drifting (Ep 3 regime shock) evaluation comparing `stateless`, `expansive_memory` (raw JSON logs), and `symbolic_world_model` (+ optional shadow-mode pre-calibration).
- **6-Variant Verifiers v1 Package (`hub/qcom_bench/`):** Covers `one-deal`, `styles`, `shelf`, `season`, `demand`, and `warehouse` (all passing `vf-validate` with `valid_rate = 1.0`, while keeping `hub/supplier_negotiation/` untouched).
- **Interactive Editorial Report:** Open [`docs/qcom-bench-v2/index.html`](docs/qcom-bench-v2/index.html) (standalone, zero-CDN, generated from [`docs/qcom-bench-v2/benchmark_data.json`](docs/qcom-bench-v2/benchmark_data.json)).

### Held-Out Benchmark Results (seeds `10000+`)

| Pillar | n | Best Public Heuristic | Score ± SE | Symbolic World Model | Score ± SE | Δ vs Heuristic | Anti-Gaming |
|---|---:|---|---:|---|---:|---:|:---:|
| `styles` | 200 | `style_reader` | +0.7001 ± 0.0205 | `symbolic_world_model` | **+0.7190 ± 0.0197** | +0.0189 | — |
| `season` | 100 | `squeezer` | +0.4958 ± 0.0129 | `symbolic_world_model` | **+0.6136 ± 0.0123** | +0.1178 | PASS |
| `demand` | 150 | `cohort_builder` | +0.3714 ± 0.0084 | `symbolic_world_model` | **+0.5020 ± 0.0154** | +0.1306 | PASS |
| `warehouse` | 150 | `sla_guardian` | +0.5505 ± 0.0147 | `symbolic_world_model` | **+0.6393 ± 0.0178** | +0.0888 | PASS |
| **Composite (equal weight)** | — | — | **+0.5294** | — | **+0.6185** | **+0.0890** | **3 / 3 PASS** |

### Continual Learning & Memory Compression (5 Episodes, Ep 3 Regime Shock)

| Suite | Worlds | Compression vs Raw JSON | Stateless Ep 4–5 | Expansive Ep 4–5 | World Model Ep 4–5 |
|---|---:|---:|---:|---:|---:|
| `warehouse_stationary` | 40 | 12.66× | +0.6588 | +0.6534 | **+0.6618** |
| `warehouse_drifting` | 40 | 12.66× | +0.6550 | +0.5336 | **+0.6502** |
| `demand_stationary` | 40 | 14.04× | +0.4701 | +0.6201 | **+0.6322** |
| `demand_drifting` | 40 | 14.04× | +0.4427 | +0.5147 | **+0.5348** |
| `season_drifting` | 12 | 29.15× | +0.5959 | +0.5923 | **+0.6083** |

### CLI & Validation

```bash
# Run full held-out QCom-Bench v2 suite evaluation
PYTHONPATH=src .venv/bin/python -m one_deal.cli suite-eval --out docs/qcom-bench-v2/benchmark_data.json --seed 10000 --workers 4

# Rebuild standalone editorial HTML report
PYTHONPATH=src .venv/bin/python scripts/build_v2_report.py

# Validate all 6 variants in hub/qcom_bench (with verifiers v1)
for v in one-deal styles shelf season demand warehouse; do
  /path/to/one-deal-hub/.venv/bin/vf-validate qcom_bench --taskset.variant "$v" -n 3 --runtime.type subprocess -c 2
done
```
