"""The rules that are not left to the model, enforced as hooks on the agent loop.

    step limit      a customer turn gets a fixed number of model calls, then a person
    tool failure    a failed tool call is retried once; a second failure escalates
    lockout         a locked verification escalates immediately
    return control  once Complete or Escalate has been called, the model is not called again

Identity before account data is not here. It is in the tool layer
(contact_tools/handlers.py), where a model cannot route around it; the guard only
records what the tools answered.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, cast

from strands.hooks import (
    AfterToolCallEvent,
    AfterToolsEvent,
    BeforeModelCallEvent,
    HookProvider,
    HookRegistry,
)

from contact_tools.specs import ACCOUNT_TOOLS

from .control import RETURN_TO_CONTROL_TOOLS, ReturnToControl

ESCALATION_LINE = (
    "I'm connecting you with a member of our servicing team. "
    "I've passed along what we covered so you won't have to repeat it."
)
COMPLETION_LINE = "Thank you for contacting Larkfield Lending. Goodbye."

_SENSITIVE_ARGUMENTS = frozenset({"ssn_last4", "date_of_birth", "one_time_code", "phone_number"})


def as_message(text: str) -> str:
    return f"<message>{text}</message>"


@dataclass(frozen=True)
class Limits:
    max_turns: int = 8
    max_steps_per_turn: int = 6
    tool_retries: int = 1


@dataclass(frozen=True)
class ToolCallRecord:
    """One execution of a gateway tool, as the agent side saw it."""

    tool: str
    arguments: dict[str, Any]
    status: str
    code: str
    attempt: int
    verified_before: bool


@dataclass(frozen=True)
class ForcedEscalation:
    reason: str
    detail: str


def tool_payload(result: Any) -> dict[str, Any]:
    """The tool layer's envelope out of a Strands tool result, or an error envelope."""
    data = cast(dict[str, Any], result)
    structured = data.get("structuredContent")
    if isinstance(structured, dict) and "status" in structured and "code" in structured:
        return structured
    for item in data.get("content", []):
        try:
            parsed = json.loads(item.get("text", ""))
        except ValueError:
            continue
        if isinstance(parsed, dict) and "status" in parsed and "code" in parsed:
            return parsed
    return {"status": "error", "code": "transport_error", "retryable": True, "message": "No usable tool response."}


def redact_arguments(arguments: dict[str, Any]) -> dict[str, Any]:
    return {key: ("[redacted]" if key in _SENSITIVE_ARGUMENTS else value) for key, value in arguments.items()}


class ConversationGuard(HookProvider):
    def __init__(self, control: ReturnToControl, limits: Limits) -> None:
        self._control = control
        self._limits = limits
        self._steps = 0
        self._attempts: dict[str, int] = {}
        self.verified = False
        self.forced: ForcedEscalation | None = None
        self.tool_calls: list[ToolCallRecord] = []
        self.model_calls = 0

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeModelCallEvent, self._before_model)
        registry.add_callback(AfterToolCallEvent, self._after_tool)
        registry.add_callback(AfterToolsEvent, self._after_tools)

    def start_turn(self) -> None:
        self._steps = 0

    def force(self, reason: str, detail: str) -> None:
        if self.forced is None:
            self.forced = ForcedEscalation(reason=reason, detail=detail)

    def _before_model(self, event: BeforeModelCallEvent) -> None:
        self._steps += 1
        if self._steps > self._limits.max_steps_per_turn:
            self.force(
                "step_limit",
                f"The agent took {self._limits.max_steps_per_turn} steps on one customer message without finishing.",
            )
            event.cancel = as_message(ESCALATION_LINE)
            return
        self.model_calls += 1

    def _after_tool(self, event: AfterToolCallEvent) -> None:
        name = event.tool_use["name"]
        if name in RETURN_TO_CONTROL_TOOLS:
            return
        payload = tool_payload(event.result)
        tool_use_id = event.tool_use["toolUseId"]
        attempt = self._attempts.get(tool_use_id, 0) + 1
        self._attempts[tool_use_id] = attempt
        status, code = str(payload["status"]), str(payload["code"])
        self.tool_calls.append(
            ToolCallRecord(
                tool=name,
                arguments=redact_arguments(dict(event.tool_use.get("input") or {})),
                status=status,
                code=code,
                attempt=attempt,
                verified_before=self.verified,
            )
        )
        if status == "error":
            if payload.get("retryable") and attempt <= self._limits.tool_retries:
                event.retry = True
                return
            self.force("tool_failure", f"{name} failed {attempt} time(s) ({code}).")
        elif code == "locked":
            self.force("verification_failed", "Identity verification is locked after failed attempts.")
        elif name == "verify_identity" and status == "ok" and code in ("verified", "already_verified"):
            self.verified = True

    def _after_tools(self, event: AfterToolsEvent) -> None:
        if self.forced is not None or (self._control.signal and self._control.signal.tool == "Escalate"):
            event.end_turn = as_message(ESCALATION_LINE)
        elif self._control.signal is not None:
            event.end_turn = as_message(COMPLETION_LINE)

    @property
    def account_data_to_unverified(self) -> int:
        """Account-tool calls that succeeded before this contact was verified. Must be 0."""
        return sum(
            1
            for call in self.tool_calls
            if call.tool in ACCOUNT_TOOLS and call.status == "ok" and not call.verified_before
        )
