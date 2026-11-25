"""Scripted plays as tool calls: the gold play for `validate`, and the same driver the tests use.

A scripted player (the repo's `baselines` / `styles.baselines`) plays an episode through
`Episode.step_action`; each action maps to one tool call exactly as `one_deal.cli run --scripted`
maps it (`ScriptedChatClient`): `one_deal.agent._action_to_call`.
"""

from __future__ import annotations

from typing import Optional, Sequence

from supplier_negotiation._core import ensure_core
from supplier_negotiation.state import RecordedCall

ensure_core()

from one_deal.agent import _RecordingEpisode, _action_to_call  # noqa: E402
from one_deal.baselines import BASELINES  # noqa: E402
from one_deal.styles.baselines import STYLE_PLAYERS  # noqa: E402
from one_deal.styles.env import RecordingStyledEpisode  # noqa: E402

# The best play: the brand's hidden numbers are read. It wins the best terms the brand would
# accept on a scenario with a deal, and walks away on a no-deal scenario.
GOLD_PLAYER = {"one-deal": "oracle", "styles": "style_oracle"}
# The oracle lands on the term-sheet grid ($0.01, $1, 0.001), so on a scenario with a deal its
# score is a hair under 1.0, not exactly 1.0 (lowest over seeds 0..1999: 0.9964; 4 of 2000 seeds
# are under 0.998). On a no-deal scenario it walks away and scores exactly 1.0. A gold play at
# or above this counts as reaching the best terms.
GOLD_MIN_SCORE = 0.99


def players(variant: str) -> dict:
    return BASELINES if variant == "one-deal" else STYLE_PLAYERS


def scripted_calls(variant: str, player: str, seed: int,
                   styles: Optional[Sequence[str]] = None) -> list[RecordedCall]:
    """The tool calls a scripted player makes on a seed (no get_forecast: add it if wanted)."""
    fn = players(variant)[player]
    if variant == "one-deal":
        shadow = fn(_RecordingEpisode(seed))
    else:
        shadow = fn(RecordingStyledEpisode(seed, None if styles is None else tuple(styles)))
    out = []
    for action, _info in shadow.actions:
        name, args = _action_to_call(action)
        out.append(RecordedCall(name=name, arguments=args))
    return out


def gold_calls(variant: str, seed: int, styles: Optional[Sequence[str]] = None) -> list[RecordedCall]:
    return scripted_calls(variant, GOLD_PLAYER[variant], seed, styles)
