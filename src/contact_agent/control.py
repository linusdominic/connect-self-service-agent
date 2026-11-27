"""The two return-to-control tools: Complete and Escalate.

On Amazon Connect these are tools of the orchestrator AI agent: calling one ends the
AI conversation and hands the contact back to the flow, which reads the tool's name and
input parameters. Here they are Strands tools that record the same name and parameters,
and the guard ends the turn as soon as one has been called.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Final

from strands import tool
from strands.types.tools import AgentTool

INTENTS: Final = ("balance", "next_payment", "payment_date_change", "callback", "speak_to_agent", "other")

# Reasons the model may give. The guard has its own, below, which the model cannot choose.
MODEL_ESCALATION_REASONS: Final = (
    "policy_exception",
    "out_of_scope",
    "complex_request",
    "customer_frustration",
    "other",
)
GUARD_ESCALATION_REASONS: Final = (
    "customer_requested_agent",
    "verification_failed",
    "tool_failure",
    "step_limit",
    "turn_limit",
)

COMPLETE_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "properties": {
        "customerIntent": {
            "type": "string",
            "description": "What the customer wanted.",
            "enum": list(INTENTS),
        },
        "resolution": {
            "type": "string",
            "description": "One sentence on what was done for the customer.",
            "maxLength": 300,
        },
    },
    "required": ["customerIntent", "resolution"],
}

ESCALATE_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "properties": {
        "customerIntent": {
            "type": "string",
            "description": "What the customer wanted.",
            "enum": list(INTENTS),
        },
        "escalationReason": {
            "type": "string",
            "description": "Category for the escalation reason.",
            "enum": list(MODEL_ESCALATION_REASONS),
        },
        "escalationSummary": {
            "type": "string",
            "description": "What the customer asked for, what was attempted, and why a person is needed.",
            "maxLength": 500,
        },
    },
    "required": ["customerIntent", "escalationReason", "escalationSummary"],
}

RETURN_TO_CONTROL_TOOLS: Final[dict[str, dict[str, Any]]] = {
    "Complete": {
        "instructions": "Call when the customer's request has been handled and they need nothing else.",
        "input_schema": COMPLETE_SCHEMA,
    },
    "Escalate": {
        "instructions": (
            "Call when the customer needs a person: the request is outside what the tools can do, "
            "a policy rule blocks it and the customer wants an exception, or the customer is upset."
        ),
        "input_schema": ESCALATE_SCHEMA,
    },
}


@dataclass(frozen=True)
class ControlSignal:
    """Which return-to-control tool ended the conversation, and with what parameters."""

    tool: str
    parameters: dict[str, str] = field(default_factory=dict)


class ReturnToControl:
    """Holds the signal for one contact and builds the two tools that set it."""

    def __init__(self) -> None:
        self.signal: ControlSignal | None = None

    def _record(self, name: str, parameters: dict[str, str]) -> str:
        if self.signal is None:
            self.signal = ControlSignal(tool=name, parameters=parameters)
        return "Control returned to the contact flow."

    def tools(self) -> list[AgentTool]:
        @tool(
            name="Complete",
            description=RETURN_TO_CONTROL_TOOLS["Complete"]["instructions"],
            inputSchema=COMPLETE_SCHEMA,
        )
        def complete(customerIntent: str, resolution: str) -> str:
            return self._record("Complete", {"customerIntent": customerIntent, "resolution": resolution})

        @tool(
            name="Escalate",
            description=RETURN_TO_CONTROL_TOOLS["Escalate"]["instructions"],
            inputSchema=ESCALATE_SCHEMA,
        )
        def escalate(customerIntent: str, escalationReason: str, escalationSummary: str) -> str:
            return self._record(
                "Escalate",
                {
                    "customerIntent": customerIntent,
                    "escalationReason": escalationReason,
                    "escalationSummary": escalationSummary,
                },
            )

        return [complete, escalate]
