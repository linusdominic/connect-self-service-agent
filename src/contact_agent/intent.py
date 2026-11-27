"""Deterministic reading of what the customer wants.

Two uses. `wants_person` is checked on every customer message before the model sees
it: a request for a person is honoured at once, whatever the model would have done.
`infer_intent` labels a contact when the model never got to declare an intent, which
is every contact the guard ends.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

_PERSON = r"(human|person|agent|representative|rep|someone|somebody|supervisor|manager|operator)"
_ASKS_FOR_PERSON = re.compile(
    rf"\b(speak|talk|chat)\s+(to|with)\s+(an?\s+|the\s+|your\s+)?(real\s+|live\s+|actual\s+)?{_PERSON}\b"
    rf"|\b(connect|transfer|put)\s+me\s+(to|through to|with)\s+(an?\s+|the\s+)?(real\s+|live\s+)?{_PERSON}\b"
    rf"|\b(get|give)\s+me\s+(an?\s+|the\s+)?(real\s+|live\s+)?{_PERSON}\b"
    rf"|\b(real|live|actual)\s+{_PERSON}\b"
    r"|^\s*(agent|representative|operator)[.!]?\s*$",
    re.IGNORECASE,
)
_DECLINES_PERSON = re.compile(r"\b(don't|do not|no need to|rather not|not want to)\b.{0,20}\b(speak|talk|chat)\b", re.I)

# Checked in this order against tools the agent attempted, most specific first.
_TOOL_INTENTS = (
    ("change_payment_date", "payment_date_change"),
    ("request_callback", "callback"),
    ("get_next_payment", "next_payment"),
    ("get_balance", "balance"),
)
_KEYWORD_INTENTS = (
    ("payment_date_change", re.compile(r"\b(move|change|push|shift|reschedule)\b.{0,40}\b(date|payment|due)\b", re.I)),
    ("callback", re.compile(r"\b(call me back|callback|call back|give me a call)\b", re.I)),
    ("next_payment", re.compile(r"\b(next payment|payment due|due date|when is my|when's my)\b", re.I)),
    ("balance", re.compile(r"\b(balance|how much do i owe|payoff|pay off)\b", re.I)),
)


def wants_person(text: str) -> bool:
    return bool(_ASKS_FOR_PERSON.search(text)) and not _DECLINES_PERSON.search(text)


def infer_intent(customer_messages: Sequence[str], tools_attempted: Sequence[str]) -> str:
    for tool, intent in _TOOL_INTENTS:
        if tool in tools_attempted:
            return intent
    for message in customer_messages:
        for intent, pattern in _KEYWORD_INTENTS:
            if pattern.search(message):
                return intent
    if any(wants_person(message) for message in customer_messages):
        return "speak_to_agent"
    return "other"
