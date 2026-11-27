"""Shaping contact data for the analytics lake.

Two pure functions and nothing else: a Connect contact record becomes one flat row,
and a chat transcript becomes one row of conversation statistics. The Lambda entry
points in lambda_entry.py wrap them for Firehose and for S3 notifications.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any


def parse_timestamp(value: str) -> datetime:
    """Parse the ISO 8601 UTC timestamps Connect writes (2026-11-02T14:00:05Z)."""
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def flatten_contact_record(record: Mapping[str, Any]) -> dict[str, Any]:
    """One analytics row per contact record.

    Raises KeyError or ValueError on a record without the fields every contact has;
    the Firehose transform reports those as ProcessingFailed rather than guessing.
    """
    attributes: Mapping[str, Any] = record.get("Attributes") or {}
    queue: Mapping[str, Any] = record.get("Queue") or {}
    initiated = parse_timestamp(record["InitiationTimestamp"])
    disconnected = parse_timestamp(record["DisconnectTimestamp"])
    updated = parse_timestamp(record.get("LastUpdateTimestamp") or record["DisconnectTimestamp"])
    outcome = attributes.get("outcome") or "abandoned"
    return {
        "contact_id": record["ContactId"],
        "channel": record["Channel"],
        "initiation_method": record.get("InitiationMethod"),
        "initiated_at": record["InitiationTimestamp"],
        "disconnected_at": record["DisconnectTimestamp"],
        "duration_seconds": int((disconnected - initiated).total_seconds()),
        "disconnect_reason": record.get("DisconnectReason"),
        "queue_name": queue.get("Name"),
        "outcome": outcome,
        "contained": outcome == "completed",
        "intent": attributes.get("customerIntent") or "unknown",
        "verified": attributes.get("verified") == "true",
        "verification_outcome": attributes.get("verificationOutcome") or "not_attempted",
        "verification_attempts": _int(attributes.get("verificationAttempts")),
        "escalation_reason": attributes.get("escalationReason") or None,
        "tool_calls": _int(attributes.get("toolCalls")),
        "tool_refusals": _int(attributes.get("toolRefusals")),
        "tool_errors": _int(attributes.get("toolErrors")),
        # Contact records are delivered at least once and can be re-sent with updates.
        # Queries keep the row with the highest value per contact.
        "updated_epoch": int(updated.timestamp()),
    }


def transcript_stats(transcript: Mapping[str, Any], *, object_key: str) -> dict[str, Any]:
    """Conversation statistics from one chat transcript object."""
    messages = [m for m in transcript.get("Transcript") or [] if m.get("Type") == "MESSAGE"]
    customer = [m for m in messages if m.get("ParticipantRole") == "CUSTOMER"]
    times = sorted(m["AbsoluteTime"] for m in messages if m.get("AbsoluteTime"))
    return {
        "contact_id": transcript["ContactId"],
        "customer_turns": len(customer),
        "agent_messages": len(messages) - len(customer),
        "first_message_at": times[0] if times else None,
        "last_message_at": times[-1] if times else None,
        "transcript_key": object_key,
    }
