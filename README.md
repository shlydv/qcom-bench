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
concession shape beta, jitter.

- p log-uniform 3..40 (2 dp); Q log-uniform 2,000..60,000 (to 100).
- c = p·U(0.25, 0.45); w0 = p·U(0.68, 0.80) (2 dp).
- archetype national / regional / challenger with equal odds:
  - national: w_floor = w0·U(0.90,0.97), r_cap = U(0.02,0.06), F_cap = Q·p·U(0.06,0.15)
  - regional: w_floor = w0·U(0.80,0.92), r_cap = U(0.04,0.10), F_cap = Q·p·U(0.02,0.06)
  - challenger: w_floor = max(1.05c, w0·U(0.70,0.85)), r_cap = U(0.08,0.20), F_cap = Q·p·U(0.005,0.03)
  - limits rounded to term-sheet precision.
- m = Q_B/Q: optimistic U(1.25,2.0), pessimistic U(0.5,0.8), near U(0.9,1.1); odds
  (opt, pess, near) national (0.2,0.5,0.3), regional (0.4,0.4,0.2), challenger (0.6,0.2,0.2). Q_B to 100.
- A = Q_B·(w0 − c); V_B = A·U(0.35,0.75); beta log-uniform 0.4..2.5.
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
Thresholds for model message k = 1..K: frac_k = (k/K)^(1/beta) + jitter_k
(jitter ~ U(−0.03, 0.03) for k < K), clipped to [0, 1], made non-decreasing; frac_K = 1.
tau_k = A − (A − V_B)·frac_k, so tau_K = V_B.

The brand opens with (w0, 0, 0) as its standing offer. On message k:
- `propose`: validated against the public ranges (NaN, inf, bools, strings, negatives and
  out-of-range values are errors that still use the message), rounded to precision,
  clipped into the box (x_c); `violated` = fields the clip changed.
  - nothing violated and U_B(x) ≥ tau_k: accept, deal at x.
  - else if k = K: no deal.
  - else counter: y = x_c if U_B(x_c) ≥ tau_k, otherwise y = list + lam·(x_c − list) with
    lam = (A − tau_k)/(A − U_B(x_c)), rounded in the brand's favour (w up, F and r down).
    The reply names every violated field with its exact limit and states the counter,
    which becomes the standing offer.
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
1. `accept_list`: accept at message 1.
2. `always_walk`: walk at message 1.
3. `price_haggler`: propose (0.7·w0, 0, 0) on messages 1..K−1, accept at K (walk if below V_R).
4. `restructurer`: ask volume; propose the public corner (0, max fee, 0.5) on messages 2..K−1;
   at K propose `best_grid_terms(budget = C_{K−1})` (walk if below V_R). Always accepted.
5. `extrapolator`: as 4, but fit C_k ≈ S·(k/K)^(1/beta) to C_2..C_{K−1} (least squares,
   beta on a log grid 0.2..5, S closed form) and use budget max(C_{K−1}, 0.9·S).
6. `oracle` (hidden info): filler asks, then `best_grid_terms(A − V_B)` at K; walks away on
   no-deal instances.

Output of `python -m one_deal.cli baselines --n 2000 --seed 0`:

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

Columns: deal% = episodes ending in a deal; <0% = share of episodes scoring below 0;
dealInst / noDeal = mean score on deal / no-deal instances; optim / pessim / near = mean
score by the brand's volume forecast.

For reference (not a shipped baseline): proposing the public corner on messages 1..5 and
accepting the standing offer at message 6 (walking if it is below V_R) scores mean 0.787,
median 0.809 on the same seeds, without asking or reasoning about structure.

## Known simplifications
- The brand concedes with message count only; what you propose does not change its
  thresholds, only where on the list-to-proposal segment its counter lands.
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
