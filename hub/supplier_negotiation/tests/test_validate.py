"""vf-validate: gold play (the hidden-information oracle) and the untouched-task check."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import one_deal
import supplier_negotiation
import supplier_negotiation.gold as gold
from supplier_negotiation.state import NegotiationState, replay

from conftest import make_task, make_trace, score_state

BIN = Path(sys.executable).parent
# The folders that hold the two packages as imported here, so the CLI test works from a checkout
# of the repo (hub/supplier_negotiation/src and src) and from a self-contained release (one folder).
SRC = os.pathsep.join(dict.fromkeys(
    str(Path(m.__file__).resolve().parents[1]) for m in (supplier_negotiation, one_deal)))


@pytest.mark.parametrize("variant", ["one-deal", "styles"])
async def test_gold_check_passes_on_many_seeds(variant):
    low = 1.0
    for seed in range(500):
        task = make_task(variant, seed)
        trace = make_trace(task, NegotiationState(variant=variant, seed=seed))
        assert await task.validate(trace) is True, (variant, seed)
        assert not replay(trace.state).tool_errors          # the oracle's moves are all expressible as tool calls
        low = min(low, trace.state and (await score_state(task, trace.state)).reward)
    assert low >= gold.GOLD_MIN_SCORE
    assert low < 0.9999  # grid rounding: on a deal the oracle is a hair under 1.0, not exactly 1.0


async def test_gold_check_covers_no_deal_scenarios_exactly():
    """On a no-deal scenario the gold play is a walk away: exactly 1.0."""
    n = 0
    for seed in range(200):
        task = make_task("one-deal", seed)
        trace = make_trace(task, NegotiationState(variant="one-deal", seed=seed))
        await task.validate(trace)
        if replay(trace.state).deal is None:
            n += 1
            assert (await score_state(task, trace.state)).reward == 1.0
    assert n > 10


async def test_gold_check_respects_a_held_out_style_filter():
    styles = ["schedule", "reciprocator", "deadline", "anchored"]
    for seed in range(60):
        task = make_task("styles", seed, styles=styles)
        trace = make_trace(task, NegotiationState(variant="styles", seed=seed, styles=styles))
        assert await task.validate(trace) is True


async def test_gold_check_fails_when_the_cap_cuts_the_play_short():
    seed = next(s for s in range(50) if len(gold.gold_calls("one-deal", s)) > 2)   # a scenario with a deal
    task = make_task("one-deal", seed, cap=1)
    assert await task.validate(make_trace(task, NegotiationState(variant="one-deal", seed=seed))) is False


@pytest.mark.parametrize("variant", ["one-deal", "styles"])
async def test_untouched_task_scores_below_one(variant):
    """vf-validate's noop check: finalize + score the freshly set-up task; valid iff reward < 1.0."""
    for seed in range(40):
        task = make_task(variant, seed)
        trace = make_trace(task, NegotiationState())
        await task.setup(trace)
        await task.finalize(trace)
        await task.score(trace)
        assert trace.reward == 0.0
        assert trace.info["negotiation"]["calls"] == []


@pytest.mark.parametrize("variant", ["one-deal", "styles"])
def test_vf_validate_cli(variant, tmp_path):
    """The real CLI, no model, no container: subprocess runtime, 4 workers."""
    env = {**os.environ, "PYTHONPATH": SRC, "PYTHONDONTWRITEBYTECODE": "1"}
    out = subprocess.run(
        [str(BIN / "vf-validate"), "supplier_negotiation", "--taskset.variant", variant, "-n", "40",
         "--runtime.type", "subprocess", "-c", "4", "-o", str(tmp_path)],
        env=env, capture_output=True, text=True, timeout=600)
    assert out.returncode == 0, out.stdout[-2000:] + out.stderr[-2000:]
    summary = json.loads(next(tmp_path.rglob("summary.json")).read_text())
    assert summary["outcomes"]["valid"] == 40 and summary["valid_rate"] == 1.0
    assert summary["checks"]["gold"]["valid"] == 40 and summary["checks"]["noop"]["valid"] == 40
