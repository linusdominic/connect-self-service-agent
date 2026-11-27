"""The tool contract: names, descriptions and input schemas.

This is the single definition. The local MCP gateway lists these to the agent, the
Terraform for AgentCore Gateway reads the exported copy (infra/tool_schemas.json),
and a unit test fails if the two drift.

`contact_id` is deliberately absent from every schema here. The model never chooses
which contact it is acting for: the caller of the tool binds it (see
contact_agent/gateway/server.py locally, and docs/deploying-to-aws.md for Connect).
"""

from __future__ import annotations

from typing import Any, Final

ACCOUNT_ID: Final[dict[str, Any]] = {
    "type": "string",
    "description": "Loan account number, for example LK-20417.",
}

CALLBACK_WINDOWS: Final = ("morning", "afternoon", "evening")
CASE_CATEGORIES: Final = (
    "payment_dispute",
    "hardship",
    "payoff_request",
    "document_request",
    "complaint",
    "other",
)

TOOL_SPECS: Final[dict[str, dict[str, Any]]] = {
    "verify_identity": {
        "description": (
            "Verify the customer's identity for one loan account. Either pass ssn_last4 and "
            "date_of_birth, or set send_code to text a one-time code to the phone on file and "
            "then pass one_time_code. Three failed attempts lock the contact. Returns status "
            "ok only when the answers match the record."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "account_id": ACCOUNT_ID,
                "ssn_last4": {
                    "type": "string",
                    "description": "Last four digits of the Social Security number.",
                },
                "date_of_birth": {"type": "string", "description": "Date of birth as YYYY-MM-DD."},
                "send_code": {"type": "boolean", "description": "Send a one-time code to the phone on file."},
                "one_time_code": {
                    "type": "string",
                    "description": "The six-digit code the customer received.",
                },
            },
            "required": ["account_id"],
        },
        "account_tool": False,
        "writes": True,
    },
    "get_balance": {
        "description": (
            "Principal balance, payoff amount and any past-due amount for the verified account. "
            "Refused unless this contact has passed verify_identity."
        ),
        "input_schema": {"type": "object", "properties": {"account_id": ACCOUNT_ID}, "required": []},
        "account_tool": True,
        "writes": False,
    },
    "get_next_payment": {
        "description": (
            "Next payment due date and amount, and whether autopay is on, for the verified "
            "account. Refused unless this contact has passed verify_identity."
        ),
        "input_schema": {"type": "object", "properties": {"account_id": ACCOUNT_ID}, "required": []},
        "account_tool": True,
        "writes": False,
    },
    "change_payment_date": {
        "description": (
            "Move the next payment due date for the verified account. Allowed once per billing "
            "cycle, at least 3 days before the current due date, to a date no more than 15 days "
            "later, and only when nothing is past due. Safe to repeat: the same request is "
            "applied once. A refusal says which rule applied."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "account_id": ACCOUNT_ID,
                "new_due_date": {"type": "string", "description": "Requested due date as YYYY-MM-DD."},
            },
            "required": ["new_due_date"],
        },
        "account_tool": True,
        "writes": True,
    },
    "request_callback": {
        "description": (
            "Ask for a servicing specialist to call the customer back. A verified customer is "
            "called on the phone on file unless another number is given; an unverified customer "
            "must give a ten-digit number. One callback per contact."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "preferred_window": {"type": "string", "enum": list(CALLBACK_WINDOWS)},
                "topic": {"type": "string", "description": "What the call is about, in a few words."},
                "phone_number": {"type": "string", "description": "Ten-digit US number to call."},
            },
            "required": ["preferred_window", "topic"],
        },
        "account_tool": False,
        "writes": True,
    },
    "create_case": {
        "description": (
            "Open a servicing case for follow-up by a person, for requests the agent cannot "
            "complete. One case per category per contact."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "category": {"type": "string", "enum": list(CASE_CATEGORIES)},
                "summary": {
                    "type": "string",
                    "description": "What the customer needs, in one or two sentences.",
                },
            },
            "required": ["category", "summary"],
        },
        "account_tool": False,
        "writes": True,
    },
}

TOOL_NAMES: Final = tuple(TOOL_SPECS)
ACCOUNT_TOOLS: Final = frozenset(name for name, spec in TOOL_SPECS.items() if spec["account_tool"])

# Added to every schema when the contract is exported for AgentCore Gateway. The tool
# layer requires it; the model-facing schema never offers it.
CONTACT_ID_PROPERTY: Final[dict[str, Any]] = {
    "type": "string",
    "description": ("Amazon Connect contact id. Bound by the caller of the tool, never chosen by the model."),
}


def gateway_schema(name: str) -> dict[str, Any]:
    """The schema a gateway target advertises: the model-facing one plus contact_id."""
    spec = TOOL_SPECS[name]
    schema = spec["input_schema"]
    return {
        "name": name,
        "description": spec["description"],
        "input_schema": {
            "type": "object",
            "properties": {"contact_id": CONTACT_ID_PROPERTY, **schema["properties"]},
            "required": ["contact_id", *schema["required"]],
        },
    }
