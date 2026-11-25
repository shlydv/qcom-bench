import itertools

import pytest
from pydantic import ValidationError

import verifiers.v1 as vf
from verifiers.v1.session import hook_boundary

from supplier_negotiation import SupplierNegotiationEnv, SupplierNegotiationTaskset
from supplier_negotiation.taskset import SupplierNegotiationEnvConfig, SupplierTasksetConfig


def tasks(**kw):
    return list(SupplierNegotiationTaskset(SupplierTasksetConfig(**kw)))


def test_defaults_and_seeds():
    ts = tasks()
    assert [t.data.seed for t in ts] == list(range(200))
    assert {t.data.variant for t in ts} == {"one-deal"}
    assert [t.data.idx for t in ts] == list(range(200))
    assert len({t.key for t in ts}) == 200


def test_first_seed_and_count():
    ts = tasks(variant="styles", first_seed=1000, num_tasks=5)
    assert [t.data.seed for t in ts] == [1000, 1001, 1002, 1003, 1004]
    assert [t.data.id for t in ts] == [f"styles-{s}" for s in range(1000, 1005)]


def test_unbounded_stream():
    cfg = SupplierTasksetConfig(unbounded=True, first_seed=50)
    ts = SupplierNegotiationTaskset(cfg)
    assert ts.INFINITE and not ts.bounded
    assert [t.data.seed for t in ts.take(3)] == [50, 51, 52]
    assert ts.take(3).bounded
    with pytest.raises(ValueError, match="infinite"):
        ts.shuffle()
    # the lazy generator never builds more than it is asked for
    assert [t.data.seed for t in itertools.islice(iter(ts), 2)] == [50, 51]
    assert [t.data.seed for t in ts.include(idx=["2:4"])] == [52, 53]
    assert not SupplierNegotiationTaskset(SupplierTasksetConfig()).INFINITE
    assert SupplierNegotiationTaskset(SupplierTasksetConfig()).bounded


def test_styles_filter():
    ts = tasks(variant="styles", styles=["deadline", "schedule"], num_tasks=3)
    assert all(t.data.styles == ["schedule", "deadline"] for t in ts)   # canonical order
    assert tasks(variant="styles", num_tasks=1)[0].data.styles is None


def test_bad_config():
    with pytest.raises(ValidationError, match="no styles|filters the styles variant"):
        SupplierTasksetConfig(variant="one-deal", styles=["schedule"])
    with pytest.raises(ValidationError, match="unknown style"):
        SupplierTasksetConfig(variant="styles", styles=["nope"])
    with pytest.raises(ValidationError):
        SupplierTasksetConfig(variant="styles", styles=[])
    with pytest.raises(ValidationError):
        SupplierTasksetConfig(variant="shelf")
    with pytest.raises(ValidationError):
        SupplierTasksetConfig(max_tool_calls=0)


def test_tool_cap_reaches_the_tasks():
    assert tasks(num_tasks=1)[0].cap == 40
    assert tasks(variant="styles", num_tasks=1)[0].cap == 40
    t = tasks(max_tool_calls=12, num_tasks=1)[0]
    assert t.cap == 12 and t.config.tools.max_tool_calls == 12
    assert SupplierNegotiationTaskset.task_type().toolsets(t.config)[0].config.max_tool_calls == 12


def test_prompts_carry_no_hidden_fields():
    t = tasks(num_tasks=1)[0]
    assert isinstance(t.data.prompt, str) and isinstance(t.data.system_prompt, str)
    dumped = t.data.model_dump(mode="json")
    assert {"variant", "seed", "styles"} <= set(dumped)


def test_library_wiring():
    task = tasks(num_tasks=1)[0]
    assert [fn.__name__ for fn in task.hooks("stop")] == ["negotiation_over"]
    assert hook_boundary(task.hooks("stop")[0], allow_trace=True) is vf.Trace
    assert [fn.__name__ for fn in task.hooks("reward")] == ["negotiation_score"]
    assert [fn.__name__ for fn in task.hooks("metric")] == ["negotiation"]
    assert [type(t).__name__ for t in type(task).toolsets(task.config)] == ["SupplierToolset"]
    cfg = SupplierNegotiationEnvConfig()
    assert cfg.agent.harness.id == "null" and cfg.agent.network_notice is False
    assert issubclass(SupplierNegotiationEnv, vf.Env)
