"""What the contact flow asks the tool layer: start a session, and summarise one.

The flow invokes this at the start of a contact, so tools only ever run for a contact
id that Connect issued, and again when the agent returns control, so the facts the
analytics rely on (was the caller verified, how many tool calls, how many refusals)
are copied into contact attributes from the tool layer's own record. They are never
taken from what the model said.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .records import Session
from .store import Store

CHANNELS = ("CHAT", "VOICE")


def verification_outcome(session: Session) -> str:
    if session.verified:
        return "verified"
    if session.locked:
        return "locked"
    if session.failed_attempts > 0:
        return "failed"
    return "not_attempted"


def summarize(session: Session) -> dict[str, str]:
    """Contact attributes for one session. Connect attributes are strings."""
    log = session.tool_log
    return {
        "verified": "true" if session.verified else "false",
        "verificationOutcome": verification_outcome(session),
        "verificationAttempts": str(session.failed_attempts + (1 if session.verified else 0)),
        "toolCalls": str(len(log)),
        "toolRefusals": str(sum(1 for entry in log if entry.status == "refused")),
        "toolErrors": str(sum(1 for entry in log if entry.status == "error")),
        "toolsUsed": ",".join(sorted({entry.tool for entry in log if entry.status == "ok"})),
    }


def handle_flow_event(store: Store, event: Mapping[str, Any], now: int) -> dict[str, str]:
    """Handle an Amazon Connect "Invoke AWS Lambda function" event.

    Connect sends {"Details": {"ContactData": {...}, "Parameters": {...}}}. The reply
    is a flat map of strings, which the flow reads as $.External.<key>.
    """
    details = event.get("Details") or {}
    contact = details.get("ContactData") or {}
    parameters = details.get("Parameters") or {}
    contact_id = contact.get("ContactId")
    action = parameters.get("action")
    if not isinstance(contact_id, str) or not contact_id:
        raise ValueError("event has no Details.ContactData.ContactId")

    if action == "start":
        channel = contact.get("Channel")
        store.create_session(contact_id, channel if channel in CHANNELS else "CHAT", now)
        return {"session": "started"}
    if action == "summary":
        session = store.get_session(contact_id)
        if session is None:
            raise LookupError(f"no session for contact {contact_id}")
        return summarize(session)
    raise ValueError(f"unknown action {action!r}")
