# supplier-negotiation

A supplier negotiation game for [verifiers](https://github.com/PrimeIntellect-ai/verifiers) (v1 API, `import verifiers.v1 as vf`).
A language model plays a retail category manager and negotiates one term sheet (wholesale price,
listing fee, revenue share) with one brand through tools. The brand is a deterministic rule
engine; the reward is computed from the final terms and scaled so that 1.0 is the best terms the
brand would accept, 0.0 is no gain over the outside option, and -1.0 is the worst.

It packages two variants of the `one_deal` environment in this repo:

- `one-deal`: the plain brand.
- `styles`: the brand follows one of five hidden negotiation styles
  (`schedule`, `reciprocator`, `deadline`, `anchored`, `impatient`).

The rules are not copied here. They live in `src/one_deal` of this repo and are frozen; a wheel
built from a checkout bundles the modules it needs (see `pyproject.toml`).

## What the model sees

- System prompt: `Episode.agent_brief()`. First user message: the runner's kickoff text. Both are
  the text `one_deal.agent.run_episode` sends.
- Seven tools, exactly `one_deal.tools.TOOL_SPECS`: `get_forecast`, `profit_calculator`,
  `get_status`, `ask_brand`, `propose_terms`, `accept_offer`, `walk_away`. Same names, schemas,
  descriptions, result text and error messages; every call is run by `one_deal.tools.call_tool`.
- Six messages to the brand (the free tools use none).

## Reward and metrics

The reward is `Episode.score()` if the talks ended (deal, walk away, final rejection, messages
used up). If they did not end (the model stopped calling tools, or hit the tool-call cap) the
reward is 0.0 on every scenario, including no-deal ones. Abandoning is not walking away: an
explicit `walk_away` on a no-deal scenario scores 1.0.

Metrics: `deal_signed`, `walked_away`, `abandoned`, `messages_used`, `tool_calls`, `tool_errors`,
`signed_below_fallback` (a signed deal whose retailer gain over the outside option is negative).

## Config (`--env.taskset.*`, or `[env.taskset]` in TOML)

| option | default | meaning |
|---|---|---|
| `variant` | `one-deal` | `one-deal` or `styles` |
| `first_seed` | `0` | first scenario seed |
| `num_tasks` | `200` | consecutive seeds to load |
| `unbounded` | `false` | stream seeds forever from `first_seed` (then every run must bound it, e.g. `-n 50`) |
| `styles` | all five | `styles` variant only: draw the brand's style from this list (hold one out by listing the other four) |
| `max_tool_calls` | `40` | tool calls per game (all tools count, errors included); past it the game is abandoned |

The default agent is the `null` harness (no bash tool, no sandbox) on a local subprocess
runtime; override with `--env.agent.*` as usual.

## Validate and run

```bash
uv pip install -e hub/supplier_negotiation        # or build the wheel (below) and install it

# no model, no container; -o keeps the output out of the checkout
vf-validate supplier_negotiation --taskset.variant styles -n 200 \
    --runtime.type subprocess -c 4 -o /path/to/scratch

# a rollout needs a model endpoint
vf-run supplier_negotiation -n 4 -r 1 --taskset.variant one-deal
```

`vf-validate` checks two things per task. Gold: the hidden-information oracle (`oracle` for
`one-deal`, `style_oracle` for `styles`) plays through the recorded-call path and must score at
least 0.99 (it lands on the term-sheet grid, so a deal scores just under 1.0; a no-deal scenario
scores exactly 1.0). Noop: the untouched task must score below 1.0 (it scores 0.0).

Build the wheel (offline, from a checkout of the repo):

```bash
python -m build --wheel --no-isolation --outdir /path/to/scratch hub/supplier_negotiation
```

Tests (from `hub/supplier_negotiation`; they put this package and the repo's `src` on the path):

```bash
python -m pytest -q
```

## How it works

The rollout state (`NegotiationState`) is plain data: variant, seed, styles filter and the ordered
list of tool calls. The `Episode` is never stored; it is rebuilt by replaying the calls through
`call_tool`, which is deterministic. The tool server, the stop condition, the reward and the
metrics all read that replay.

## Differences from the repo's own runner

The prompts, tools, results and scoring are the same as `one_deal.agent.run_episode` (the parity
tests compare them call by call). The loop around them is the `null` harness, so two things
differ, and scores from the two runners are not interchangeable until they are measured side by
side on one model:

- A reply with no tool call ends the run, which is then abandoned (reward 0). The repo's runner
  nudges the model and allows two such replies in a row.
- A call with invalid JSON arguments or an unknown tool name is answered by the harness and never
  reaches the tool server, so it is not counted in `tool_calls` / `tool_errors` and does not use
  the cap (the repo's runner counts every call). Set `--env.agent.max-turns` as a backstop.

## Status

- Real model: one `vf-run` of 4 games (`one-deal` seeds 0 to 3, Inkling 2 Mini through an
  OpenAI-compatible endpoint, 26 Nov 2026) finished 4 of 4 with no tool errors and the reward,
  metrics and recorded calls filled in. Four games say the plumbing works; they do not compare
  the two runners' scores.
- Publishing: `scripts/make_hub_release.py --out DIR` writes a self-contained copy (this package
  plus the `one_deal` files it needs, with a hash manifest). Its own tests and `vf-validate` on
  200 seeds per variant pass from that copy alone.
- Not checked: running the tool server in a container or a remote sandbox.
