"""Unit tests for the expanded 6-variant qcom_bench verifiers v1 package."""

import pytest

from qcom_bench.gold import GOLD_MIN_SCORE, gold_calls
from qcom_bench.state import QComState, VARIANTS, env_bundle, prompts, replay, reward_of


@pytest.mark.parametrize("variant", VARIANTS)
def test_all_variants_prompts_and_tools(variant):
    sys_p, usr_p = prompts(variant, 0)
    assert len(sys_p) > 80 and len(usr_p) > 20
    specs, _, _ = env_bundle(variant)
    assert len(specs) >= 7


@pytest.mark.parametrize("variant", VARIANTS)
def test_gold_replay_reaches_high_score(variant):
    st = QComState(variant=variant, seed=0, calls=gold_calls(variant, 0))
    ep = replay(st)
    sc = reward_of(variant, ep)
    floor = GOLD_MIN_SCORE[variant]
    assert sc >= floor, f"{variant} gold score {sc:.3f} < {floor}"
