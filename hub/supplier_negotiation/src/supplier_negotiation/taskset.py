"""The taskset: seeds -> tasks, the game's prompts, and scoring from the replayed state."""

from __future__ import annotations

import itertools
from collections.abc import Iterator
from typing import Literal, Optional

from pydantic import Field, model_validator

import verifiers.v1 as vf

from supplier_negotiation._core import ensure_core
from supplier_negotiation.gold import GOLD_MIN_SCORE, gold_calls
from supplier_negotiation.state import (NegotiationState, VARIANTS, canonical_styles, max_tool_calls,
                                        metrics_of, prompts, replay, reward_of)
from supplier_negotiation.toolset import SupplierToolset, SupplierToolsetConfig

ensure_core()

from one_deal.styles.scenario import StylesError  # noqa: E402


class SupplierData(vf.TaskData):
    variant: str
    seed: int
    styles: Optional[list[str]] = None


class SupplierTaskConfig(vf.TaskConfig):
    tools: SupplierToolsetConfig = SupplierToolsetConfig()


class SupplierTask(vf.Task[SupplierData, NegotiationState, SupplierTaskConfig]):
    @classmethod
    def toolsets(cls, config: SupplierTaskConfig) -> list[vf.Toolset]:
        return [SupplierToolset(config.tools)]

    @property
    def cap(self) -> int:
        return max_tool_calls(self.config.tools.max_tool_calls, self.data.variant)

    async def setup(self, trace: vf.Trace) -> None:
        trace.state.variant = self.data.variant
        trace.state.seed = self.data.seed
        trace.state.styles = self.data.styles

    @vf.stop
    async def negotiation_over(self, trace: vf.Trace) -> bool:
        """End the run when the talks have ended or the tool-call cap is used up. (Checked
        before each model call; the toolset enforces the cap inside a batch of calls.)"""
        state = trace.state
        if not state.initialised:
            return False
        return replay(state).done or len(state.calls) >= self.cap

    @vf.reward
    async def negotiation_score(self, trace: vf.Trace) -> float:
        return reward_of(replay(trace.state))

    @vf.metric
    async def negotiation(self, trace: vf.Trace) -> dict[str, float]:
        return metrics_of(replay(trace.state))

    async def finalize(self, trace: vf.Trace) -> None:
        """Copy the plain-data state into the saved trace (`trace.state` itself is not saved)."""
        trace.info["negotiation"] = trace.state.model_dump(mode="json", exclude={"artifacts"})

    async def validate(self, trace: vf.Trace) -> bool:
        """Gold check: play the best play the repo has (the hidden-information oracle, or the
        per-style perfect player) through the recorded-call path and require its reward to be
        within GOLD_MIN_SCORE of 1.0. The play is cut to the tool-call cap, as a rollout's would
        be. (vf-validate's noop check separately requires an untouched task to score below 1.0.)"""
        calls = gold_calls(self.data.variant, self.data.seed, self.data.styles)[: self.cap]
        trace.state.calls = calls
        return await self.negotiation_score(trace) >= GOLD_MIN_SCORE


class SupplierTasksetConfig(vf.TasksetConfig):
    variant: Literal["one-deal", "styles"] = "one-deal"
    """`one-deal`: the plain brand. `styles`: the brand follows one of five hidden styles."""
    first_seed: int = Field(0, ge=0)
    """The first scenario seed."""
    num_tasks: int = Field(200, ge=1)
    """How many consecutive seeds to load (first_seed .. first_seed + num_tasks - 1)."""
    unbounded: bool = False
    """Stream seeds forever from first_seed (num_tasks is ignored). Every run must then bound
    the taskset itself, e.g. `-n 50` or a closed `--select.include.idx` range."""
    styles: Optional[list[str]] = None
    """Styles variant only: draw the brand's style from this list (hold one out by listing the
    other four). None = all five."""
    max_tool_calls: Optional[int] = Field(None, ge=1)
    """Tool calls allowed per game; past it the game is abandoned (reward 0). None = the
    existing runner's default for the variant (40, shared by both)."""
    task: SupplierTaskConfig = SupplierTaskConfig()

    @model_validator(mode="after")
    def _check(self):
        if self.variant not in VARIANTS:
            raise ValueError(f"unknown variant {self.variant!r}")
        if self.styles is not None:
            if self.variant != "styles":
                raise ValueError("`styles` filters the styles variant; the one-deal variant has none")
            try:
                canonical_styles(self.styles)
            except StylesError as e:
                raise ValueError(str(e)) from e
        return self


class SupplierNegotiationTaskset(vf.Taskset[SupplierTask, SupplierTasksetConfig]):
    @property
    def INFINITE(self) -> bool:  # type: ignore[override]
        return self.config.unbounded

    def load(self) -> Iterator[SupplierTask]:
        cfg = self.config
        styles = canonical_styles(cfg.styles)
        task_config = cfg.task
        if cfg.max_tool_calls is not None:
            task_config = task_config.model_copy(update={
                "tools": task_config.tools.model_copy(update={"max_tool_calls": cfg.max_tool_calls})})
        seeds = (itertools.count(cfg.first_seed) if cfg.unbounded
                 else range(cfg.first_seed, cfg.first_seed + cfg.num_tasks))
        for seed in seeds:
            system, user = prompts(cfg.variant, seed, styles)
            yield SupplierTask(
                SupplierData(id=f"{cfg.variant}-{seed}", name=f"{cfg.variant} seed {seed}",
                             prompt=user, system_prompt=system,
                             variant=cfg.variant, seed=seed, styles=styles),
                task_config)


class SupplierNegotiationEnvConfig(vf.EnvConfig):
    # No bash tool, no sandbox: the model gets the seven negotiation tools and nothing else, and
    # the brief reaches it unchanged (no network notice appended).
    agent: vf.AgentConfig = vf.AgentConfig(harness={"id": "null"}, runtime=vf.SubprocessConfig(),
                                           network_notice=False)


class SupplierNegotiationEnv(vf.Env[SupplierNegotiationEnvConfig]):
    async def run(self, task: vf.Task, agents: vf.Agents) -> None:
        await agents.agent.run(task)
