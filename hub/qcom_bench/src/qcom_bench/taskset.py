"""Unified verifiers v1 Taskset & Env covering all 6 QCom-Bench v2 variants."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Literal, Optional

from pydantic import Field

import verifiers.v1 as vf

from qcom_bench.gold import GOLD_MIN_SCORE, gold_calls
from qcom_bench.state import QComState, max_tool_calls, prompts, replay, reward_of
from qcom_bench.toolset import QComToolset, QComToolsetConfig


class QComData(vf.TaskData):
    variant: str
    seed: int


class QComTaskConfig(vf.TaskConfig):
    tools: QComToolsetConfig = QComToolsetConfig()


class QComTask(vf.Task[QComData, QComState, QComTaskConfig]):
    @classmethod
    def toolsets(cls, config: QComTaskConfig) -> list[vf.Toolset]:
        return [QComToolset(config.tools)]

    @property
    def cap(self) -> int:
        return max_tool_calls(self.config.tools.max_tool_calls, self.data.variant)

    async def setup(self, trace: vf.Trace) -> None:
        trace.state.variant = self.data.variant
        trace.state.seed = self.data.seed

    @vf.stop
    async def episode_over(self, trace: vf.Trace) -> bool:
        if not trace.state.initialised:
            return False
        return replay(trace.state).done or len(trace.state.calls) >= self.cap

    @vf.reward
    async def qcom_score(self, trace: vf.Trace) -> float:
        return reward_of(self.data.variant, replay(trace.state))

    @vf.metric
    async def qcom_metrics(self, trace: vf.Trace) -> dict[str, float]:
        ep = replay(trace.state)
        return {
            "done": float(ep.done),
            "tool_calls": float(len(trace.state.calls)),
            "tool_errors": float(getattr(ep, "tool_errors", 0)),
        }

    async def validate(self, trace: vf.Trace) -> bool:
        calls = gold_calls(self.data.variant, self.data.seed)[: self.cap]
        trace.state.calls = calls
        sc = await self.qcom_score(trace)
        # Ensure noop scores below 1.0 (separate check done by vf-validate)
        return sc >= GOLD_MIN_SCORE.get(self.data.variant, 0.90)


class QComTasksetConfig(vf.TasksetConfig):
    variant: Literal["one-deal", "styles", "shelf", "season", "demand", "warehouse"] = "demand"
    first_seed: int = Field(0, ge=0)
    num_tasks: int = Field(20, ge=1)
    max_tool_calls: Optional[int] = Field(None, ge=1)
    task: QComTaskConfig = QComTaskConfig()


class QComBenchTaskset(vf.Taskset[QComTask, QComTasksetConfig]):
    def load(self) -> Iterator[QComTask]:
        cfg = self.config
        task_config = cfg.task.model_copy(update={
            "tools": cfg.task.tools.model_copy(update={
                "variant": cfg.variant,
                "max_tool_calls": cfg.max_tool_calls,
            })
        })
        for seed in range(cfg.first_seed, cfg.first_seed + cfg.num_tasks):
            sys_p, usr_p = prompts(cfg.variant, seed)
            yield QComTask(
                QComData(id=f"{cfg.variant}-{seed}", name=f"{cfg.variant} seed {seed}",
                         prompt=usr_p, system_prompt=sys_p, variant=cfg.variant, seed=seed),
                task_config,
            )


class QComBenchEnvConfig(vf.EnvConfig):
    agent: vf.AgentConfig = vf.AgentConfig(
        harness={"id": "null"},
        runtime=vf.SubprocessConfig(),
        network_notice=False,
    )


class QComBenchEnv(vf.Env[QComBenchEnvConfig]):
    async def run(self, task: vf.Task, agents: vf.Agents) -> None:
        await agents.agent.run(task)
