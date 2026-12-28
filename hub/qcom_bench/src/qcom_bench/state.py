"""Plain-data rollout state & deterministic replay for all 6 QCom-Bench v2 variants."""

from __future__ import annotations

import json
from typing import Any, Optional, Sequence

from pydantic import BaseModel, Field

import verifiers.v1 as vf

from qcom_bench._core import ensure_core

ensure_core()

from one_deal.agent import ABANDONED_SCORE, default_max_tool_calls  # noqa: E402

VARIANTS = ("one-deal", "styles", "shelf", "season", "demand", "warehouse")


class RecordedCall(BaseModel):
    name: str
    arguments: Optional[dict[str, Any]] = None


class QComState(vf.State):
    variant: str = ""
    seed: int = -1
    calls: list[RecordedCall] = Field(default_factory=list)

    @property
    def initialised(self) -> bool:
        return self.variant in VARIANTS and self.seed >= 0


def env_bundle(variant: str):
    """Return (tool_specs, call_tool, dumps_fn) for a variant."""
    if variant in ("one-deal", "styles"):
        from one_deal.tools import TOOL_SPECS, call_tool
        return TOOL_SPECS, call_tool, json.dumps
    if variant == "shelf":
        from one_deal.shelf.tools import TOOL_SPECS, call_tool
        return TOOL_SPECS, call_tool, lambda r: json.dumps(r, separators=(",", ":"))
    if variant == "season":
        from one_deal.season.tools import TOOL_SPECS, call_tool
        return TOOL_SPECS, call_tool, lambda r: json.dumps(r, separators=(",", ":"))
    if variant == "demand":
        from one_deal.demand.tools import TOOL_SPECS, call_tool
        return TOOL_SPECS, call_tool, lambda r: json.dumps(r, separators=(",", ":"))
    if variant == "warehouse":
        from one_deal.warehouse.tools import TOOL_SPECS, call_tool
        return TOOL_SPECS, call_tool, lambda r: json.dumps(r, separators=(",", ":"))
    raise ValueError(f"unknown variant {variant!r}")


def new_episode(variant: str, seed: int):
    if variant == "one-deal":
        from one_deal.env import Episode
        return Episode(seed)
    if variant == "styles":
        from one_deal.styles.env import StyledEpisode
        return StyledEpisode(seed)
    if variant == "shelf":
        from one_deal.shelf.env import ShelfEpisode
        return ShelfEpisode(seed)
    if variant == "season":
        from one_deal.season.tools import SeasonToolEpisode
        return SeasonToolEpisode(seed)
    if variant == "demand":
        from one_deal.demand.tools import DemandToolEpisode
        return DemandToolEpisode(seed)
    if variant == "warehouse":
        from one_deal.warehouse.tools import WarehouseToolEpisode
        return WarehouseToolEpisode(seed)
    raise ValueError(f"unknown variant {variant!r}")


def prompts(variant: str, seed: int) -> tuple[str, str]:
    ep = new_episode(variant, seed)
    if variant in ("one-deal", "styles"):
        from one_deal.agent import kickoff
        return ep.agent_brief(), kickoff(ep)
    if variant == "shelf":
        from one_deal.shelf.env import kickoff
        return ep.agent_brief(), kickoff(ep)
    if variant == "season":
        from one_deal.season.brief import kickoff
        return ep.agent_brief(), kickoff(ep)
    if variant == "demand":
        from one_deal.demand.tools import kickoff
        return ep.agent_brief(), kickoff(ep)
    if variant == "warehouse":
        from one_deal.warehouse.tools import kickoff
        return ep.agent_brief(), kickoff(ep)
    raise ValueError(f"unknown variant {variant!r}")


def max_tool_calls(configured: Optional[int], variant: str) -> int:
    return configured if configured is not None else default_max_tool_calls(variant)


def replay(state: QComState, calls: Optional[Sequence[RecordedCall]] = None):
    if not state.initialised:
        raise ValueError("QComState is uninitialised")
    ep = new_episode(state.variant, state.seed)
    _, call_fn, _ = env_bundle(state.variant)
    for c in state.calls if calls is None else calls:
        call_fn(ep, c.name, c.arguments or {})
    return ep


def reward_of(variant: str, ep) -> float:
    if not ep.done:
        if variant in ("one-deal", "styles"):
            return ABANDONED_SCORE
        if variant == "shelf":
            ep.finish()
            return float(ep.result()["score"])
        if variant == "season":
            from one_deal.season.tools import complete_abandoned
            complete_abandoned(ep)
            return float(ep.result()["score"])
        if variant == "demand":
            from one_deal.demand.tools import complete_abandoned
            complete_abandoned(ep)
            return float(ep.result()["score"])
        if variant == "warehouse":
            from one_deal.warehouse.tools import complete_abandoned
            complete_abandoned(ep)
            return float(ep.result()["score"])
    if variant in ("one-deal", "styles"):
        return float(ep.score())
    return float(ep.result()["score"])
