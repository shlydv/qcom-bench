"""Styled episode: a one-deal Episode whose brand follows the scenario's hidden style."""

from __future__ import annotations

from typing import Optional, Sequence, Union

from ..env import Episode, StepResult
from ..messages import agent_brief, brief
from .brand import StyledBrand
from .scenario import StyledScenario, generate_styled

# v4's sentence about growing flexibility, as it appears in each brief, and its replacement
_V4_AGENT = ("- It becomes more flexible with each productive exchange: a serious proposal, or your first\n"
             "  question about its volume plan. Repeated or off-topic questions are not productive.\n")
_V4_TEXT = ("- It becomes more flexible with each productive exchange: a serious proposal, or your first\n"
            "  question about its volume plan. Repeated or off-topic questions and unreadable messages\n"
            "  are not productive.\n")
_NEW_AGENT = ("- Brands differ in how they negotiate and in what makes them move. You have to read this\n"
              "  brand from its responses. A serious proposal, or your first question about its volume\n"
              "  plan, is a productive exchange; repeated or off-topic questions are not productive.\n")
_NEW_TEXT = ("- Brands differ in how they negotiate and in what makes them move. You have to read this\n"
             "  brand from its responses. A serious proposal, or your first question about its volume\n"
             "  plan, is a productive exchange; repeated or off-topic questions and unreadable messages\n"
             "  are not productive.\n")


def styled_agent_brief(s) -> str:
    text = agent_brief(s)
    assert _V4_AGENT in text
    return text.replace(_V4_AGENT, _NEW_AGENT)


def styled_brief(s) -> str:
    text = brief(s)
    assert _V4_TEXT in text
    return text.replace(_V4_TEXT, _NEW_TEXT)


WRAP_UP_T = [
    "We would like to wrap this up now.",
    "Let us aim to close this out today.",
    "Our team wants to finish this round and sign.",
]
WITHDRAWN_T = [
    "Our earlier offer is withdrawn.",
    "The offer we made before is no longer available.",
]


class StyledEpisode(Episode):
    def __init__(self, scenario: Union[int, StyledScenario], styles: Optional[Sequence[str]] = None):
        if not isinstance(scenario, StyledScenario):
            scenario = generate_styled(scenario, styles)
        super().__init__(scenario)
        self.brand = StyledBrand(self.s)
        self._brief = styled_brief(self.s)
        self.transcript[0]["text"] = self._brief

    def agent_brief(self) -> str:
        return styled_agent_brief(self.s)

    def _play(self, text, action, err) -> StepResult:
        res = super()._play(text, action, err)
        s = self.s
        if s.style != "impatient":
            return res
        info = self.infos[-1]
        if info["kind"] != "counter":
            return res
        ns = s.style_params["n_star"]
        n = info["engaged_rounds"]
        if n == ns:
            sentence = WRAP_UP_T[self._cue_pick("wrap", len(WRAP_UP_T))]
            info["wrap_up"] = True
        elif n > ns:
            sentence = WITHDRAWN_T[self._cue_pick("withdrawn", len(WITHDRAWN_T))]
            info["offer_withdrawn"] = True
        else:
            return res
        head, sep, tail = res.reply.partition("\nSTANDING OFFER:")
        reply = head + " " + sentence + sep + tail
        self.transcript[-1]["text"] = reply
        return StepResult(reply, res.done, info)

    def _cue_pick(self, tag: str, n: int) -> int:
        """Wording of the impatience cues: a function of the seed and the message number only,
        so it never touches the reply generator's stream (v4 wording stays the same)."""
        import random
        return random.Random(f"cue:{tag}:{self.s.seed}:{self.k}").randrange(n)


class RecordingStyledEpisode(StyledEpisode):
    """Records every action that reached the brand with its info (for ScriptedChatClient)."""

    def __init__(self, scenario, styles=None):
        super().__init__(scenario, styles)
        self.actions: list = []

    def step_action(self, action):
        res = super().step_action(action)
        self.actions.append((dict(action), res.info))
        return res
