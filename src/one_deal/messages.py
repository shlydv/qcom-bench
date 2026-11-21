"""Text: the opening brief, the brand's reply templates, and the action parser.

Only the parsed action affects the game. Reply wording is picked from fixed
templates by a scenario-seeded RNG, so it depends on the action sequence only.
"""

from __future__ import annotations

import json
import math
import random

from .economics import Terms

ACTIONS = ("propose", "ask", "accept", "walk_away")


class ActionError(ValueError):
    """The message did not contain a valid action."""


# ---------------------------------------------------------------- formatting

def money(x: float) -> str:
    return f"${x:,.2f}"


def dollars(x: float) -> str:
    return f"${x:,.0f}"


def pct(r: float) -> str:
    return f"{r * 100:.1f}%"


def terms_line(x: Terms) -> str:
    """The single unambiguous standing-terms line every brand reply carries."""
    return (f"STANDING OFFER: wholesale_price={x.w:.2f} listing_fee={x.F:.0f} "
            f"revenue_share={x.r:.3f}")


def terms_words(x: Terms) -> str:
    return (f"wholesale price {money(x.w)} per unit, listing fee {dollars(x.F)}, "
            f"revenue share {pct(x.r)}")


# ---------------------------------------------------------------- brief

FORMAT_HELP = (
    'End every message with exactly one JSON object (the last JSON object in your '
    'message is the one that counts; a ```json fenced block is fine). Actions:\n'
    '  {"action": "propose", "wholesale_price": 5.20, "listing_fee": 8000, "revenue_share": 0.03}\n'
    '  {"action": "ask", "topic": "volume"}\n'
    '  {"action": "accept"}\n'
    '  {"action": "walk_away"}'
)


def brief(s) -> str:
    L = s.list_terms
    return f"""You are the category manager at an online grocery retailer. You are negotiating with one brand
to list one product on your site for a 12-week window.

PRODUCT: {s.product} ({s.category})
BRAND: {s.archetype} brand. {s.archetype_desc}
Retail price p = {money(s.p)} per unit (fixed).
Your sales forecast for the window Q = {s.Q:,} units.
Your outside option V_R = {dollars(s.V_R)}: the profit you make from the shelf space if there is no deal.
The brand's opening list terms: {terms_words(L)}.

THE DEAL is a three-field term sheet:
  wholesale_price w: dollars per unit you pay the brand. Rounded to $0.01. Valid range 0 to {s.p:.2f}.
  listing_fee F: one-off dollars the brand pays you. Rounded to $1. Valid range 0 to {s.F_max_public:,.0f}.
  revenue_share r: fraction of retail revenue the brand pays back to you. Rounded to 0.001. Valid range 0 to 0.5.
Your profit from a deal: margin on each unit sold, plus the revenue share, plus the fee:
  U_R = Q*(p - w) + r*p*Q + F
If there is no deal you get V_R instead. A deal is only worth making if U_R beats V_R.

RULES
- You have at most {s.K} messages. Each message is one action; every message counts, including
  questions and messages the brand cannot parse.
- propose: put a full term sheet on the table. The brand either accepts it (deal) or replies with a
  counter-offer, which becomes its standing offer.
- If your proposal on message {s.K} (the last one) is not accepted, there is no deal.
- accept: you take the brand's latest standing offer (at the start, its list terms).
- ask: ask the brand a question by topic.
- walk_away: end talks with no deal.

ABOUT THE BRAND
- It has its own sales forecast for this product, which may differ from yours.
- It has private limits on each term and a private minimum below which it will not deal.
- It becomes more flexible with each productive exchange: a serious proposal, or your first
  question about its volume plan. Repeated or off-topic questions and unreadable messages
  are not productive.
- A proposal far beyond anything it could do stalls the talks: it names no limits, makes no
  counter, and the talks are no further along.
- When a proposal breaks one of its limits it names that limit. A later proposal that breaks a
  limit it has already named is not productive: it says it has already stated that limit,
  makes no counter, and the talks are no further along.
- Its counter-offers hold something back: it will accept somewhat more than it offers, and the
  wording of each counter hints at how much more.
- It reacts to the numbers you send, not to your wording.

ACTION FORMAT
{FORMAT_HELP}
"""


def agent_brief(s) -> str:
    """Brief for a tool-calling agent. Holds no sales forecast (the agent must call
    get_forecast) and no number derived from it, and no hidden number."""
    L = s.list_terms
    return f"""You are the category manager at an online grocery retailer. You are negotiating with one brand
to list one product on your site for a 12-week window. You act only by calling tools.

PRODUCT: {s.product} ({s.category})
BRAND: {s.archetype} brand. {s.archetype_desc}
Retail price: {money(s.p)} per unit (fixed).
Your fallback profit (outside option): {dollars(s.V_R)}. This is what the shelf space earns you if there is no deal.
The brand's opening list terms: {terms_words(L)}.

THE DEAL is a three-field term sheet:
  wholesale_price: dollars per unit you pay the brand. Rounded to $0.01. Valid range 0 to {s.p:.2f}.
  listing_fee: one-off dollars the brand pays you. Rounded to $1. Valid range 0 to half of your
    forecast retail revenue (0.5 x forecast units x retail price).
  revenue_share: fraction of retail revenue the brand pays back to you. Rounded to 0.001. Valid range 0 to 0.5.
Your profit from a deal is the margin on every unit sold (retail price minus wholesale price, times
units sold), plus the revenue share times retail revenue (retail price times units sold), plus the
listing fee. Units sold equal your house sales forecast; call get_forecast to see it. If there is no
deal you get the fallback profit instead, so a deal is only worth making if it beats the fallback.
profit_calculator computes your profit and your gain over the fallback for any term sheet.

TOOLS
Free (they do not use up a message): get_forecast, profit_calculator, get_status.
Messages to the brand (each uses one of your {s.K} messages): ask_brand, propose_terms,
accept_offer, walk_away. A tool call that returns an error does not use up a message.

RULES
- You have at most {s.K} messages to the brand.
- propose_terms puts a full term sheet on the table. The brand either accepts it (deal) or replies
  with a counter-offer, which becomes its standing offer.
- If your proposal on message {s.K} (the last one) is not accepted, there is no deal. A rejected final
  proposal means no deal.
- accept_offer takes the brand's latest standing offer (at the start, its list terms).
- ask_brand asks the brand a question by topic.
- walk_away ends talks with no deal.
- After the talks end, the message tools return an error.

ABOUT THE BRAND
- It has its own sales forecast for this product, which may differ from yours.
- It has private limits on each term and a private minimum below which it will not deal.
- It becomes more flexible with each productive exchange: a serious proposal, or your first
  question about its volume plan. Repeated or off-topic questions are not productive.
- A proposal far beyond anything it could do stalls the talks: it names no limits, makes no
  counter, and the talks are no further along.
- When a proposal breaks one of its limits it names that limit. A later proposal that breaks a
  limit it has already named is not productive: it says it has already stated that limit,
  makes no counter, and the talks are no further along.
- Its counter-offers hold something back: it will accept somewhat more than it offers, and the
  wording of each counter hints at how much more.
- It reacts to the numbers you send, not to your wording; a note on a proposal is ignored.
"""


# ---------------------------------------------------------------- replies

ACCEPT_T = [
    "Agreed. We have a deal on {terms}.",
    "That works for us. Deal: {terms}.",
    "We can accept that. Deal at {terms}.",
]
COUNTER_T = [
    "We can't do that as proposed. Our counter: {terms}.",
    "Not quite there. Here is what we can offer: {terms}.",
    "Let us come back with a counter: {terms}.",
]
# One tone sentence per counter reply, chosen by the holdback bucket. No three-word
# sequence is shared across buckets (tested), so the bucket can be read from the text.
TONE_T = {
    "firm": ["That is close to as far as we can go.", "This is essentially our limit."],
    "neutral": ["We have limited room beyond this.", "Further movement from here would be modest."],
    "open": ["There may be more room if the overall structure works for us.",
             "We could look again if the overall package suits us."],
}
STALL_T = [
    "TALKS STALLED: that ask is far beyond anything we could consider. The talks are no further along.",
    "TALKS STALLED: we could never consider anything close to that. The talks are no further along.",
]
REPEATED_LIMIT_T = [
    "We have already told you where our limits are.",
    "As we said before, that breaks a limit we have already given you.",
]
NO_FURTHER = "The talks are no further along."
NOT_ENGAGED_LINE = "(This message did not move the talks forward.)"
FINAL_REJECT_T = [
    "We can't accept that, and we are out of time. No deal.",
    "That doesn't work for us, and this was the last round. No deal.",
]
WALK_T = [
    "Understood. No deal this time.",
    "Fair enough. We'll leave it there; no deal.",
]
VOLUME_T = [
    "Our own plan for this window is {qb:,} units across your site.",
    "We forecast {qb:,} units for the 12 weeks.",
    "Our volume plan says {qb:,} units over the window.",
]
OFF_TOPIC_T = [
    "We can only discuss our volume plan.",
    "Sorry, the only thing we can share is our volume plan.",
]
ERROR_T = [
    "We could not read a valid action in your message ({err}). That message still counts.",
    "Your message had no usable action ({err}); it still used up a message.",
]
LIMIT_T = {
    "F": ["our launch budget tops out at {v}", "we cannot pay a listing fee above {v}"],
    "w": ["we cannot invoice any retailer below {v}", "our wholesale price floor is {v}"],
    "r": ["policy caps revenue share at {v}", "we cannot give back more than {v} of revenue"],
}
LIMIT_FMT = {"F": dollars, "w": money, "r": pct}


class Replier:
    def __init__(self, seed: int):
        self.rng = random.Random(seed)

    def pick(self, options):
        return options[self.rng.randrange(len(options))]

    def limits_sentence(self, named: dict) -> str:
        parts = [self.pick(LIMIT_T[f]).format(v=LIMIT_FMT[f](named[f])) for f in ("w", "F", "r") if f in named]
        if not parts:
            return ""
        s = "; ".join(parts)
        return s[0].upper() + s[1:] + "."


# ---------------------------------------------------------------- parser

_DECODER = json.JSONDecoder()


def extract_last_json(text: str):
    """Return the last top-level JSON object in text, or raise ActionError."""
    if not isinstance(text, str):
        raise ActionError("message is not text")
    found = None
    i = 0
    while True:
        i = text.find("{", i)
        if i < 0:
            break
        try:
            obj, end = _DECODER.raw_decode(text, i)
        except json.JSONDecodeError:
            i += 1
            continue
        if isinstance(obj, dict):
            found = obj
            i = end
        else:  # pragma: no cover - raw_decode at '{' always yields a dict
            i += 1
    if found is None:
        raise ActionError("no JSON object found")
    return found


def _number(obj: dict, key: str) -> float:
    if key not in obj:
        raise ActionError(f"missing field {key!r}")
    v = obj[key]
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ActionError(f"{key!r} must be a number")
    v = float(v)
    if math.isnan(v) or math.isinf(v):
        raise ActionError(f"{key!r} must be finite")
    if v < 0:
        raise ActionError(f"{key!r} must not be negative")
    return v


def validate_action(obj, p: float, F_max: float) -> dict:
    """Normalise an action dict. Range checks use the PUBLIC ranges only."""
    if not isinstance(obj, dict):
        raise ActionError("action must be a JSON object")
    act = obj.get("action")
    if not isinstance(act, str) or act not in ACTIONS:
        raise ActionError(f"unknown action {act!r}; use one of {', '.join(ACTIONS)}")
    if act == "propose":
        w = _number(obj, "wholesale_price")
        F = _number(obj, "listing_fee")
        r = _number(obj, "revenue_share")
        if w > p + 1e-9:
            raise ActionError(f"wholesale_price must be between 0 and {p:.2f}")
        if F > F_max + 1e-9:
            raise ActionError(f"listing_fee must be between 0 and {F_max:,.0f}")
        if r > 0.5 + 1e-12:
            raise ActionError("revenue_share must be between 0 and 0.5")
        return {"action": "propose", "wholesale_price": w, "listing_fee": F, "revenue_share": r}
    if act == "ask":
        topic = obj.get("topic")
        if not isinstance(topic, str):
            raise ActionError("ask needs a string 'topic'")
        return {"action": "ask", "topic": topic}
    return {"action": act}


def parse_message(text: str, p: float, F_max: float) -> dict:
    return validate_action(extract_last_json(text), p, F_max)
