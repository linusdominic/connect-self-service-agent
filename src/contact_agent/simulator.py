"""The contact simulator: plays a scripted chat contact the way the inbound flow would run it.

Per contact it does what flows/inbound-self-service.json does on Amazon Connect:

    1. invoke the session function (start), greet the customer
    2. hand the conversation to the self-service agent until it returns control
    3. invoke the session function (summary) and copy the result to contact attributes
    4. Complete -> disconnect; Escalate -> set the queue and transfer, with the handoff summary
    (a customer who leaves mid-conversation ends the flow there: the record says "abandoned")

and then what Connect itself would do: write the contact record to the stream and the
chat transcript to S3. Customer messages come from the scenario; agent turns come from
the scripted model driving the real agent and tools.

Timestamps are simulated (a fixed start per contact, plus typing and response times
derived from message length and step counts), so durations are a property of the
scenario and identical on every run.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from .contact import Ending, SelfServiceContact
from .guard import Limits, ToolCallRecord
from .handoff import build_handoff, redact
from .models import build_model
from .platform import Platform
from .records import Utterance, build_contact_record, build_transcript, transcript_key
from .scenarios import Scenario

GREETING = "Thanks for contacting Larkfield Lending. I'm an automated assistant. How can I help with your loan today?"
SIMULATION_START = datetime(2026, 11, 2, 14, 0, 0, tzinfo=UTC)
SECONDS_BETWEEN_CONTACTS = 240
CHANNEL = "CHAT"


class SimClock:
    def __init__(self, start: datetime) -> None:
        self._now = start

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> datetime:
        self._now += timedelta(seconds=round(seconds))
        return self._now


@dataclass
class ContactResult:
    scenario_id: str
    contact_id: str
    outcome: str
    intent: str
    escalation_reason: str | None
    ended_by: str | None
    session_summary: dict[str, str]
    customer_turns: int
    turns_scripted: int
    duration_seconds: int
    model_calls: int
    tool_calls: list[ToolCallRecord]
    account_data_to_unverified: int
    handoff_summary: str | None
    utterances: list[Utterance]
    record: dict[str, Any]
    transcript_key: str
    error: str | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def verified(self) -> bool:
        return self.session_summary.get("verified") == "true"

    @property
    def verification(self) -> str:
        return self.session_summary.get("verificationOutcome", "not_attempted")


def contact_id_for(run_id: str, scenario_id: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"larkfield/{run_id}/{scenario_id}"))


def _describe(exc: BaseException) -> str:
    parts: list[str] = []
    current: BaseException | None = exc
    while current is not None and len(parts) < 4:
        parts.append(f"{type(current).__name__}: {current}")
        current = current.__cause__ or current.__context__
    return " <- ".join(parts)


def play(
    scenario: Scenario,
    platform: Platform,
    *,
    run_id: str,
    index: int = 0,
    limits: Limits | None = None,
    model_provider: str = "scripted",
) -> ContactResult:
    contact_id = contact_id_for(run_id, scenario.id)
    clock = SimClock(SIMULATION_START + timedelta(seconds=index * SECONDS_BETWEEN_CONTACTS))
    initiated_at = clock.now()

    platform.start_contact(contact_id, CHANNEL)
    utterances = [Utterance("SYSTEM", GREETING, clock.advance(1))]
    model = build_model(model_provider, script=[turn.steps for turn in scenario.turns])
    error: str | None = None
    ending: Ending | None = None
    customer_messages: Sequence[str] = ()

    with platform.connect_tools(contact_id) as tools:
        contact = SelfServiceContact(model=model, tools=tools.list_tools_sync(), limits=limits)
        for turn in scenario.turns:
            text = turn.customer
            if "{code}" in text:
                if scenario.account is None:
                    raise ValueError(f"{scenario.id}: a scenario that reads a code needs an account")
                text = text.replace("{code}", platform.read_one_time_code(scenario.account))
            utterances.append(Utterance("CUSTOMER", text, clock.advance(3 + 0.06 * len(text))))
            steps_before = contact.guard.model_calls
            calls_before = len(contact.guard.tool_calls)
            try:
                result = contact.handle(text)
            except Exception as exc:
                error = _describe(exc)
                break
            clock.advance(
                1.5 * (contact.guard.model_calls - steps_before) + 0.4 * (len(contact.guard.tool_calls) - calls_before)
            )
            utterances.extend(Utterance("SYSTEM", message, clock.advance(1)) for message in result.messages)
            if result.ending is not None:
                ending = result.ending
                break
        guard = contact.guard
        customer_messages = tuple(contact.customer_messages)

    # Control is back with the flow, unless the customer left first: then the flow never
    # runs again and the record keeps the one attribute set before the conversation.
    disconnected_at = clock.advance(1)
    handoff_summary: str | None = None
    escalation_reason: str | None = None
    if ending is None:
        outcome, intent = "abandoned", "unknown"
        summary: dict[str, str] = {}
        attributes: dict[str, str] = {"outcome": outcome}
    else:
        outcome, intent = ending.outcome, ending.intent
        summary = platform.summarize_contact(contact_id)
        attributes = {"outcome": outcome, "customerIntent": intent, **summary}
        if outcome == "escalated":
            assert ending.reason is not None
            handoff = build_handoff(
                intent=intent,
                reason=ending.reason,
                detail=ending.detail,
                session_summary=summary,
                tool_calls=guard.tool_calls,
                customer_messages=customer_messages,
            )
            attributes |= handoff.attributes()
            handoff_summary = handoff.summary()
            escalation_reason = ending.reason
        else:
            attributes["resolution"] = redact(ending.detail)[:300]

    record = build_contact_record(
        instance=platform.instance,
        contact_id=contact_id,
        channel=CHANNEL,
        initiated_at=initiated_at,
        disconnected_at=disconnected_at,
        disconnect_reason={"completed": "CONTACT_FLOW_DISCONNECT", "abandoned": "CUSTOMER_DISCONNECT"}.get(
            outcome, "OTHER"
        ),
        attributes=attributes,
        enqueued_at=disconnected_at if outcome == "escalated" else None,
    )
    key = transcript_key(platform.instance, contact_id, initiated_at)
    platform.store_transcript(
        key, build_transcript(instance=platform.instance, contact_id=contact_id, utterances=utterances)
    )
    platform.emit_contact_record(record)

    return ContactResult(
        scenario_id=scenario.id,
        contact_id=contact_id,
        outcome=outcome,
        intent=intent,
        escalation_reason=escalation_reason,
        ended_by=ending.source if ending is not None else None,
        session_summary=summary,
        customer_turns=len(customer_messages),
        turns_scripted=len(scenario.turns),
        duration_seconds=int((disconnected_at - initiated_at).total_seconds()),
        model_calls=guard.model_calls,
        tool_calls=list(guard.tool_calls),
        account_data_to_unverified=guard.account_data_to_unverified,
        handoff_summary=handoff_summary,
        utterances=utterances,
        record=record,
        transcript_key=key,
        error=error,
    )
