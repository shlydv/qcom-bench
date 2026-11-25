"""Rollout state as plain data, and everything rebuilt from it.

The state holds the game's identity (variant, seed, styles filter) and the ordered list of tool
calls made. It never holds an `Episode`: the episode is rebuilt by replaying the recorded calls
through `one_deal.tools.call_tool`. The engine is deterministic (the brand and its reply
wording are functions of the seed and the calls), so the replay reaches the same state, and the
toolset, the stop condition, the reward and the metrics all read the same replay.
"""

from __future__ import annotations

from typing import Any, Optional, Sequence

from pydantic import BaseModel, Field

import verifiers.v1 as vf

from supplier_negotiation._core import ensure_core

ensure_core()

from one_deal.agent import ABANDONED_SCORE, default_max_tool_calls, kickoff  # noqa: E402
from one_deal.env import Episode  # noqa: E402
from one_deal.styles.env import StyledEpisode  # noqa: E402
from one_deal.styles.scenario import check_styles  # noqa: E402
from one_deal.tools import call_tool  # noqa: E402

VARIANTS = ("one-deal", "styles")


class RecordedCall(BaseModel):
    """One tool call as the model made it: the tool name and its JSON arguments."""

    name: str
    arguments: Optional[dict[str, Any]] = None


class NegotiationState(vf.State):
    """Everything a rollout needs to rebuild its game. JSON-serialisable by construction."""

    variant: str = ""
    seed: int = -1
    styles: Optional[list[str]] = None
    calls: list[RecordedCall] = Field(default_factory=list)

    @property
    def initialised(self) -> bool:
        return self.variant in VARIANTS and self.seed >= 0


def canonical_styles(styles: Optional[Sequence[str]]) -> Optional[list[str]]:
    """The styles filter in the engine's canonical order (None = all five); raises on a bad name."""
    checked = check_styles(styles)
    return None if checked is None else list(checked)


def new_episode(variant: str, seed: int, styles: Optional[Sequence[str]] = None) -> Episode:
    if variant == "one-deal":
        if styles is not None:
            raise ValueError("the one-deal variant has no styles; use variant 'styles' to filter them")
        return Episode(seed)
    if variant == "styles":
        return StyledEpisode(seed, None if styles is None else tuple(styles))
    raise ValueError(f"unknown variant {variant!r}; use one of {', '.join(VARIANTS)}")


def prompts(variant: str, seed: int, styles: Optional[Sequence[str]] = None) -> tuple[str, str]:
    """(system prompt, first user message): what `one_deal.agent.run_episode` sends a model."""
    ep = new_episode(variant, seed, styles)
    return ep.agent_brief(), kickoff(ep)


def max_tool_calls(configured: Optional[int], variant: str) -> int:
    """The tool-call cap: the configured value, else the existing runner's default for the variant."""
    return configured if configured is not None else default_max_tool_calls(variant)


def replay(state: NegotiationState, calls: Optional[Sequence[RecordedCall]] = None) -> Episode:
    """Rebuild the episode by replaying the recorded calls (or the first `calls` given)."""
    if not state.initialised:
        raise ValueError("the rollout state has no game yet (variant/seed unset): Task.setup did not run")
    ep = new_episode(state.variant, state.seed, state.styles)
    for call in state.calls if calls is None else calls:
        call_tool(ep, call.name, call.arguments)
    return ep


def reward_of(ep: Episode) -> float:
    """Finished: `Episode.score()`. Not finished (the model stopped, or hit the cap): the
    existing runner's abandoned score, on every scenario including no-deal ones. Abandoning is
    not walking away; an explicit walk_away ends the episode and is scored by `score()`."""
    return ep.score() if ep.done else ABANDONED_SCORE


def walked_away(ep: Episode) -> bool:
    return any(info["kind"] == "walk" for info in ep.infos)


def signed_below_fallback(ep: Episode) -> bool:
    """A signed deal whose retailer gain over the outside option is negative
    (`scripts/arm_compare.py::gain`: (p - w)*Q + r*p*Q + F - outside_option < 0)."""
    return ep.deal is not None and ep.gain() < 0


def metrics_of(ep: Episode) -> dict[str, float]:
    return {
        "deal_signed": float(ep.deal is not None),
        "walked_away": float(walked_away(ep)),
        "abandoned": float(not ep.done),
        "messages_used": float(ep.k),
        "tool_calls": float(sum(ep.tool_calls.values())),
        "tool_errors": float(ep.tool_errors),
        "signed_below_fallback": float(signed_below_fallback(ep)),
    }
