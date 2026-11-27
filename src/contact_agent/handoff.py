"""The summary a person receives with an escalated contact.

Built from records, not from the model's account of the conversation: the verified
flag and attempt count come from the tool layer's session summary, and "what was
tried" is the list of tool calls with the outcome each one actually had. The model
contributes one thing, its stated reason, and only when it chose to escalate.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from .guard import ToolCallRecord

MAX_SUMMARY_CHARS = 500
_SENSITIVE = re.compile(r"\d{4}-\d{2}-\d{2}|\d{4,}")


def redact(text: str) -> str:
    """Remove long digit runs and dates (card, SSN and birth-date fragments) from free text."""
    return _SENSITIVE.sub("[redacted]", text)


@dataclass(frozen=True)
class Handoff:
    intent: str
    reason: str
    detail: str
    verified: bool
    verification_outcome: str
    verification_attempts: int
    tried: tuple[str, ...]
    last_customer_message: str

    def summary(self) -> str:
        identity = self.verification_outcome.replace("_", " ")
        if self.verification_attempts:
            identity += f" ({self.verification_attempts} attempt{'s' if self.verification_attempts != 1 else ''})"
        parts = [
            f"Wants: {self.intent}.",
            f"Identity: {identity}.",
            f"Tried: {'; '.join(self.tried) if self.tried else 'nothing yet'}.",
            f"Escalated: {self.reason}. {self.detail}".rstrip(),
            f'Last message: "{self.last_customer_message}"',
        ]
        text = " ".join(parts)
        return text if len(text) <= MAX_SUMMARY_CHARS else text[: MAX_SUMMARY_CHARS - 3] + "..."

    def attributes(self) -> dict[str, str]:
        return {"escalationReason": self.reason, "escalationSummary": self.summary()}


def describe_tool_calls(calls: Sequence[ToolCallRecord]) -> tuple[str, ...]:
    """Collapse the call log to one line per (tool, outcome), in first-seen order, with counts."""
    counts: dict[tuple[str, str, str], int] = {}
    for call in calls:
        key = (call.tool, call.status, call.code)
        counts[key] = counts.get(key, 0) + 1
    lines = []
    for (tool, status, code), count in counts.items():
        outcome = "ok" if status == "ok" else f"{status} ({code})"
        lines.append(f"{tool} {outcome}" + (f" x{count}" if count > 1 else ""))
    return tuple(lines)


def build_handoff(
    *,
    intent: str,
    reason: str,
    detail: str,
    session_summary: Mapping[str, str],
    tool_calls: Sequence[ToolCallRecord],
    customer_messages: Sequence[str],
) -> Handoff:
    return Handoff(
        intent=intent,
        reason=reason,
        detail=redact(detail.strip()),
        verified=session_summary.get("verified") == "true",
        verification_outcome=session_summary.get("verificationOutcome", "not_attempted"),
        verification_attempts=int(session_summary.get("verificationAttempts", "0") or 0),
        tried=describe_tool_calls(tool_calls),
        last_customer_message=redact(customer_messages[-1]) if customer_messages else "",
    )
