"""Episode API: brief, step(text), step_action(action), score(), transcript."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Optional, Union

from .brand import Brand
from .economics import Terms, retailer_profit
from .messages import (ACCEPT_T, COUNTER_T, ERROR_T, FINAL_REJECT_T, FORMAT_HELP, NO_FURTHER,
                       NOT_ENGAGED_LINE, OFF_TOPIC_T, REPEATED_LIMIT_T, STALL_T, TONE_T,
                       VOLUME_T, WALK_T, ActionError, Replier, agent_brief, brief, parse_message,
                       terms_line, terms_words, validate_action)
from .scenario import Scenario, generate


class EpisodeDone(RuntimeError):
    pass


@dataclass
class StepResult:
    reply: str
    done: bool
    info: dict


def score_deal(s: Scenario, deal: Optional[Terms]) -> float:
    gain = retailer_profit(deal, s.p, s.Q) - s.V_R if deal is not None else 0.0
    best = max(s.U_R_star - s.V_R, 0.0)
    if best > 0:
        return max(-1.0, min(1.0, gain / best))
    if deal is None:
        return 1.0
    return min(0.0, max(-1.0, gain / (0.1 * s.V_R)))


class Episode:
    def __init__(self, scenario: Union[int, Scenario]):
        self.s = scenario if isinstance(scenario, Scenario) else generate(scenario)
        self.brand = Brand(self.s)
        self.replier = Replier(self.s.reply_seed)
        self.k = 0
        self.done = False
        self.deal: Optional[Terms] = None
        self.outcome: Optional[str] = None  # deal | no_deal
        self.named_limits: dict = {}
        self.volume_known = False
        self._brief = brief(self.s)
        # tool layer bookkeeping (see tools.py); unused by the text interface
        self.tool_calls: dict = {}
        self.tool_errors = 0
        self.transcript = [{"role": "brand", "k": 0, "text": self._brief}]
        self.infos: list = []  # the info dict of every step, in order

    def brief(self) -> str:
        return self._brief

    def agent_brief(self) -> str:
        """Brief for tool-calling agents: no forecast, no hidden number (see tools.py)."""
        return agent_brief(self.s)

    @property
    def standing(self) -> Terms:
        return self.brand.standing

    # ------------------------------------------------------------ stepping
    def step(self, text: str) -> StepResult:
        """Parse a model message (free text ending in one JSON object) and play it."""
        self._check_open()
        try:
            action = parse_message(text, self.s.p, self.s.F_max_public)
            err = None
        except ActionError as e:
            action, err = None, str(e)
        return self._play(text, action, err)

    def step_action(self, action: dict) -> StepResult:
        """Scripted play: same validation as step(), no text parsing."""
        self._check_open()
        try:
            a = validate_action(action, self.s.p, self.s.F_max_public)
            err = None
        except ActionError as e:
            a, err = None, str(e)
        try:
            text = json.dumps(action)
        except (TypeError, ValueError):
            text = repr(action)
        return self._play(text, a, err)

    def _check_open(self):
        if self.done:
            raise EpisodeDone("episode is over")

    def _play(self, text: str, action: Optional[dict], err: Optional[str]) -> StepResult:
        s = self.s
        self.k += 1
        k = self.k
        self.transcript.append({"role": "retailer", "k": k, "text": text})
        pick = self.replier.pick
        info = {"k": k, "action": action, "error": err, "violated": {}, "counter_scaled": False,
                "tone": None}

        if action is None:
            body = pick(ERROR_T).format(err=err) + "\n" + FORMAT_HELP
            kind = "error"
            dec = None
        else:
            dec = self.brand.respond(k, action)
            kind = dec.kind
            if dec.proposal is not None:
                info["proposal"] = dec.proposal._asdict()
            if kind == "accept":
                self.deal = dec.deal
                body = pick(ACCEPT_T).format(terms=terms_words(dec.deal))
            elif kind == "counter":
                self.named_limits.update(dec.violated)
                info["violated"] = dict(dec.violated)
                info["counter_scaled"] = dec.scaled
                lim = self.replier.limits_sentence(dec.violated)
                body = ((lim + " " if lim else "") + pick(COUNTER_T).format(terms=terms_words(dec.counter))
                        + " " + pick(TONE_T[s.tone]))
                info["tone"] = s.tone
            elif kind == "final_reject":
                self.named_limits.update(dec.violated)
                info["violated"] = dict(dec.violated)
                lim = self.replier.limits_sentence(dec.violated)
                body = (lim + " " if lim else "") + pick(FINAL_REJECT_T)
            elif kind == "walk":
                body = pick(WALK_T)
            elif kind == "volume":
                self.volume_known = True
                body = pick(VOLUME_T).format(qb=s.Q_B)
            elif kind == "stall":
                body = pick(STALL_T)
            elif kind == "repeated_limit":
                # restate the already-named limit(s); name any limit broken for the first time
                self.named_limits.update(dec.violated)
                info["violated"] = dict(dec.violated)
                info["repeated_limits"] = sorted(dec.repeated)
                parts = [pick(REPEATED_LIMIT_T), self.replier.limits_sentence(dec.repeated)]
                if dec.violated:
                    parts.append(self.replier.limits_sentence(dec.violated))
                parts.append(NO_FURTHER)
                body = " ".join(parts)
            else:  # off_topic
                body = pick(OFF_TOPIC_T)
        engaged = dec is not None and dec.engaged
        if kind in ("error", "off_topic", "volume") and not engaged:
            body += " " + NOT_ENGAGED_LINE

        if self.deal is not None:
            self.done, self.outcome = True, "deal"
        elif (dec is not None and dec.done) or k >= s.K:
            self.done, self.outcome = True, "no_deal"
            if kind not in ("final_reject", "walk"):
                body += " That was your last message. No deal."

        if self.done:
            status = f"TALKS ENDED: {'DEAL' if self.outcome == 'deal' else 'NO DEAL'}."
        else:
            status = f"Messages used: {k} of {s.K}. Productive exchanges so far: {self.brand.n}."
        reply = f"{body}\n{terms_line(self.standing)}\n{status}"
        self.transcript.append({"role": "brand", "k": k, "text": reply})

        info.update({
            "kind": kind,
            "engaged": engaged,
            "engaged_rounds": self.brand.n,
            "standing_offer": self.standing.as_dict(),
            "messages_used": k,
            "messages_left": s.K - k,
            "done": self.done,
            "outcome": self.outcome,
            "deal": self.deal.as_dict() if self.deal is not None else None,
            "limits_named": {"wholesale_price_floor" if f == "w" else
                             "listing_fee_cap" if f == "F" else "revenue_share_cap": v
                             for f, v in self.named_limits.items()},
            "brand_volume": s.Q_B if self.volume_known else None,
        })
        self.infos.append(info)
        return StepResult(reply, self.done, info)

    # ------------------------------------------------------------ scoring
    def gain(self) -> float:
        if self.deal is None:
            return 0.0
        return retailer_profit(self.deal, self.s.p, self.s.Q) - self.s.V_R

    def score(self) -> float:
        if not self.done:
            raise RuntimeError("episode not finished")
        return score_deal(self.s, self.deal)
