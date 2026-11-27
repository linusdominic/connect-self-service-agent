"""One contact handled by the self-service agent.

`SelfServiceContact` is the orchestrator agent plus the deterministic rules around it.
It takes customer messages one at a time and reports what the customer sees and, when
the conversation is over, how control goes back to the contact flow.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from importlib import resources
from typing import Any

from strands import Agent
from strands.models import Model

from .control import INTENTS, MODEL_ESCALATION_REASONS, ReturnToControl
from .guard import ESCALATION_LINE, ConversationGuard, Limits
from .intent import infer_intent, wants_person

_MESSAGE = re.compile(r"<message>(.*?)</message>", re.DOTALL)


def system_prompt() -> str:
    return resources.files("contact_agent").joinpath("prompts/orchestration.md").read_text(encoding="utf-8")


@dataclass(frozen=True)
class Ending:
    """How the AI conversation ended and what the flow is told."""

    tool: str  # "Complete" or "Escalate", the return-to-control tool
    source: str  # "model" or "guard"
    intent: str
    reason: str | None
    detail: str

    @property
    def outcome(self) -> str:
        return "completed" if self.tool == "Complete" else "escalated"


@dataclass(frozen=True)
class TurnResult:
    messages: tuple[str, ...]
    ending: Ending | None


def visible_messages(messages: Sequence[Any]) -> tuple[str, ...]:
    """What the customer is shown: the contents of <message> tags in assistant text."""
    shown: list[str] = []
    for message in messages:
        if message["role"] != "assistant":
            continue
        for block in message["content"]:
            if "text" in block:
                shown.extend(text.strip() for text in _MESSAGE.findall(block["text"]) if text.strip())
    return tuple(shown)


class SelfServiceContact:
    def __init__(self, *, model: Model, tools: Sequence[Any], limits: Limits | None = None) -> None:
        self.limits = limits or Limits()
        self.control = ReturnToControl()
        self.guard = ConversationGuard(self.control, self.limits)
        self.agent = Agent(
            model=model,
            tools=[*tools, *self.control.tools()],
            system_prompt=system_prompt(),
            hooks=[self.guard],
            callback_handler=None,
        )
        self.customer_messages: list[str] = []
        self.ending: Ending | None = None

    @property
    def turns(self) -> int:
        return len(self.customer_messages)

    def _intent(self, declared: str | None = None) -> str:
        if declared in INTENTS:
            assert declared is not None
            return declared
        return infer_intent(self.customer_messages, [call.tool for call in self.guard.tool_calls])

    def _guard_ending(self, reason: str, detail: str) -> Ending:
        return Ending(tool="Escalate", source="guard", intent=self._intent(), reason=reason, detail=detail)

    def handle(self, text: str) -> TurnResult:
        if self.ending is not None:
            raise RuntimeError("this contact has already returned control to the flow")
        self.customer_messages.append(text)

        # Checked before the model sees the message.
        if wants_person(text):
            self.ending = self._guard_ending("customer_requested_agent", "The customer asked for a person.")
            return TurnResult((ESCALATION_LINE,), self.ending)
        if self.turns > self.limits.max_turns:
            self.ending = self._guard_ending(
                "turn_limit", f"Not resolved after {self.limits.max_turns} customer messages."
            )
            return TurnResult((ESCALATION_LINE,), self.ending)

        self.guard.start_turn()
        before = len(self.agent.messages)
        self.agent(text)
        shown = visible_messages(self.agent.messages[before:])

        signal = self.control.signal
        if self.guard.forced is not None:
            self.ending = self._guard_ending(self.guard.forced.reason, self.guard.forced.detail)
        elif signal is not None and signal.tool == "Escalate":
            reason = signal.parameters.get("escalationReason")
            self.ending = Ending(
                tool="Escalate",
                source="model",
                intent=self._intent(signal.parameters.get("customerIntent")),
                reason=reason if reason in MODEL_ESCALATION_REASONS else "other",
                detail=signal.parameters.get("escalationSummary", ""),
            )
        elif signal is not None:
            self.ending = Ending(
                tool="Complete",
                source="model",
                intent=self._intent(signal.parameters.get("customerIntent")),
                reason=None,
                detail=signal.parameters.get("resolution", ""),
            )
        return TurnResult(shown, self.ending)
