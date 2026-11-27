"""Contact records, transcripts, the handoff summary and the rows the lake receives."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from contact_agent.guard import ToolCallRecord
from contact_agent.handoff import MAX_SUMMARY_CHARS, build_handoff, describe_tool_calls, redact
from contact_agent.intent import infer_intent, wants_person
from contact_agent.platform import LOCAL_INSTANCE, flow_event
from contact_agent.records import (
    CONTACT_RECORD_FIELDS,
    Utterance,
    build_contact_record,
    build_transcript,
    transcript_key,
    validate_contact_record,
)
from contact_tools.dynamo import (
    account_from_item,
    account_to_item,
    request_from_item,
    request_to_item,
    session_from_item,
)
from contact_tools.pipeline import flatten_contact_record, transcript_stats
from contact_tools.records import Account, DueDateChange, ServiceRequest, Session, ToolLogEntry
from contact_tools.session import handle_flow_event, summarize
from contact_tools.store import MemoryStore

START = datetime(2026, 11, 2, 14, 0, 0, tzinfo=UTC)
CONTACT_ID = "0b0f4c9e-6a0d-5a55-9d7c-0d9c3a1f2b11"


def record(outcome: str = "escalated", **attributes: str) -> dict[str, Any]:
    escalated = outcome == "escalated"
    return build_contact_record(
        instance=LOCAL_INSTANCE,
        contact_id=CONTACT_ID,
        channel="CHAT",
        initiated_at=START,
        disconnected_at=START + timedelta(seconds=42),
        disconnect_reason="OTHER" if escalated else "CONTACT_FLOW_DISCONNECT",
        attributes={"outcome": outcome, **attributes},
        enqueued_at=START + timedelta(seconds=42) if escalated else None,
    )


# --- contact record -----------------------------------------------------------------


def test_contact_record_has_exactly_the_expected_fields() -> None:
    built = record(customerIntent="balance", verified="true", toolCalls="3")
    assert set(built) == set(CONTACT_RECORD_FIELDS)
    assert validate_contact_record(built) == []
    assert built["AWSContactTraceRecordFormatVersion"] == "2017-03-10"
    assert (built["InitiationTimestamp"], built["DisconnectTimestamp"]) == (
        "2026-11-02T14:00:00Z",
        "2026-11-02T14:00:42Z",
    )
    assert built["InitiationMethod"] == "API"
    assert built["Queue"] == {
        "ARN": f"{LOCAL_INSTANCE.arn}/queue/{LOCAL_INSTANCE.queue_id}",
        "Name": "servicing-escalations",
        "EnqueueTimestamp": "2026-11-02T14:00:42Z",
        "DequeueTimestamp": None,
        "Duration": 0,
    }
    assert json.loads(json.dumps(built)) == built


def test_contained_contact_has_no_queue_and_string_attributes() -> None:
    built = build_contact_record(
        instance=LOCAL_INSTANCE,
        contact_id=CONTACT_ID,
        channel="VOICE",
        initiated_at=START,
        disconnected_at=START + timedelta(seconds=5),
        disconnect_reason="CONTACT_FLOW_DISCONNECT",
        attributes={"outcome": "completed", "toolCalls": 3},  # type: ignore[dict-item]
        enqueued_at=None,
    )
    assert built["Queue"] is None and built["InitiationMethod"] == "INBOUND"
    assert built["Attributes"] == {"outcome": "completed", "toolCalls": "3"}
    assert validate_contact_record(built) == []


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (lambda r: r.pop("ContactId"), "missing field ContactId"),
        (lambda r: r.update(Extra=1), "unexpected field Extra"),
        (lambda r: r.update(Channel="EMAIL"), "Channel 'EMAIL' is not CHAT or VOICE"),
        (
            lambda r: r.update(DisconnectTimestamp="2026-11-02 14:00:42"),
            "DisconnectTimestamp is not an ISO 8601 UTC timestamp",
        ),
        (lambda r: r.update(DisconnectTimestamp="2026-11-02T13:00:00Z"), "the contact disconnects before it starts"),
        (lambda r: r["Attributes"].update(toolCalls=3), "Attributes must map strings to strings"),
        (lambda r: r.update(Queue={"Name": "q"}), "Queue does not have the expected fields"),
        (lambda r: r.update(AgentConnectionAttempts="0"), "AgentConnectionAttempts has type str"),
    ],
)
def test_validation_catches_a_malformed_record(change: Any, problem: str) -> None:
    built = record()
    change(built)
    assert problem in validate_contact_record(built)


# --- flattening for the lake --------------------------------------------------------


def test_flatten_escalated_record() -> None:
    row = flatten_contact_record(
        record(
            customerIntent="payment_date_change",
            verified="true",
            verificationOutcome="verified",
            verificationAttempts="1",
            escalationReason="policy_exception",
            escalationSummary="Wants: payment_date_change. Free text that must not reach the table.",
            toolCalls="2",
            toolRefusals="1",
            toolErrors="0",
        )
    )
    assert row == {
        "contact_id": CONTACT_ID,
        "channel": "CHAT",
        "initiation_method": "API",
        "initiated_at": "2026-11-02T14:00:00Z",
        "disconnected_at": "2026-11-02T14:00:42Z",
        "duration_seconds": 42,
        "disconnect_reason": "OTHER",
        "queue_name": "servicing-escalations",
        "outcome": "escalated",
        "contained": False,
        "intent": "payment_date_change",
        "verified": True,
        "verification_outcome": "verified",
        "verification_attempts": 1,
        "escalation_reason": "policy_exception",
        "tool_calls": 2,
        "tool_refusals": 1,
        "tool_errors": 0,
        "updated_epoch": int((START + timedelta(seconds=42)).timestamp()),
    }


def test_flatten_defaults_for_a_contact_the_flow_never_finished() -> None:
    built = record(outcome="abandoned")
    row = flatten_contact_record(built)
    assert (row["outcome"], row["contained"], row["intent"]) == ("abandoned", False, "unknown")
    assert (row["verified"], row["verification_outcome"], row["tool_calls"]) == (False, "not_attempted", 0)

    built["Attributes"] = {}
    assert flatten_contact_record(built)["outcome"] == "abandoned"
    built["Attributes"] = {"outcome": "completed", "toolCalls": "many"}
    assert flatten_contact_record(built)["tool_calls"] == 0


def test_firehose_transform_marks_bad_records_and_keeps_good_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    from contact_tools import lambda_entry

    good = base64.b64encode(json.dumps(record("completed")).encode()).decode()
    broken = base64.b64encode(b'{"ContactId": "x"}').decode()
    not_json = base64.b64encode(b"\xff\xfe").decode()
    event = {
        "records": [
            {"recordId": "1", "data": good},
            {"recordId": "2", "data": broken},
            {"recordId": "3", "data": not_json},
        ]
    }
    out = lambda_entry.transform_handler(event, None)["records"]
    assert [(r["recordId"], r["result"]) for r in out] == [
        ("1", "Ok"),
        ("2", "ProcessingFailed"),
        ("3", "ProcessingFailed"),
    ]
    line = base64.b64decode(out[0]["data"]).decode()
    assert line.endswith("\n") and json.loads(line)["contact_id"] == CONTACT_ID
    assert out[1]["data"] == broken


# --- transcripts --------------------------------------------------------------------


def test_transcript_shape_and_statistics() -> None:
    utterances = [
        Utterance("SYSTEM", "How can I help?", START + timedelta(seconds=1)),
        Utterance("CUSTOMER", "Balance please.", START + timedelta(seconds=6)),
        Utterance("SYSTEM", "Let me verify you.", START + timedelta(seconds=9)),
        Utterance("CUSTOMER", "OK.", START + timedelta(seconds=14)),
    ]
    transcript = build_transcript(instance=LOCAL_INSTANCE, contact_id=CONTACT_ID, utterances=utterances)
    assert (transcript["ContactId"], transcript["InstanceId"]) == (CONTACT_ID, LOCAL_INSTANCE.instance_id)
    first = transcript["Transcript"][0]
    assert set(first) == {
        "AbsoluteTime",
        "Content",
        "ContentType",
        "Id",
        "Type",
        "ParticipantId",
        "DisplayName",
        "ParticipantRole",
    }
    assert (first["AbsoluteTime"], first["ParticipantRole"], first["Type"]) == (
        "2026-11-02T14:00:01.000Z",
        "SYSTEM",
        "MESSAGE",
    )
    assert len({message["Id"] for message in transcript["Transcript"]}) == 4

    key = transcript_key(LOCAL_INSTANCE, CONTACT_ID, START)
    assert key == f"connect/larkfield-servicing/ChatTranscripts/2026/11/02/{CONTACT_ID}_20261102T1400_UTC.json"
    assert transcript_stats(transcript, object_key=key) == {
        "contact_id": CONTACT_ID,
        "customer_turns": 2,
        "agent_messages": 2,
        "first_message_at": "2026-11-02T14:00:01.000Z",
        "last_message_at": "2026-11-02T14:00:14.000Z",
        "transcript_key": key,
    }
    assert (
        transcript_stats({"ContactId": "c", "Transcript": [{"Type": "EVENT"}]}, object_key="k")["customer_turns"] == 0
    )


# --- the flow's Lambda --------------------------------------------------------------


def test_flow_starts_a_session_once_and_summarises_it() -> None:
    store = MemoryStore()
    assert handle_flow_event(store, flow_event(LOCAL_INSTANCE, "c-1", "CHAT", "start"), 100) == {"session": "started"}
    handle_flow_event(store, flow_event(LOCAL_INSTANCE, "c-1", "VOICE", "start"), 200)
    session = store.get_session("c-1")
    assert session is not None and (session.channel, session.started_at) == ("CHAT", 100)

    store.record_failed_attempt("c-1")
    store.append_tool_log("c-1", ToolLogEntry("verify_identity", "refused", "verification_failed", False))
    store.mark_verified("c-1", "LK-1", "knowledge")
    store.append_tool_log("c-1", ToolLogEntry("verify_identity", "ok", "verified", False))
    store.append_tool_log("c-1", ToolLogEntry("get_balance", "ok", "balance", True))
    store.append_tool_log("c-1", ToolLogEntry("get_next_payment", "error", "internal_error", True))
    assert handle_flow_event(store, flow_event(LOCAL_INSTANCE, "c-1", "CHAT", "summary"), 300) == {
        "verified": "true",
        "verificationOutcome": "verified",
        "verificationAttempts": "2",
        "toolCalls": "4",
        "toolRefusals": "1",
        "toolErrors": "1",
        "toolsUsed": "get_balance,verify_identity",
    }


def test_flow_event_errors() -> None:
    store = MemoryStore()
    with pytest.raises(ValueError, match="ContactId"):
        handle_flow_event(store, {"Details": {"Parameters": {"action": "start"}}}, 0)
    with pytest.raises(LookupError):
        handle_flow_event(store, flow_event(LOCAL_INSTANCE, "nobody", "CHAT", "summary"), 0)
    with pytest.raises(ValueError, match="unknown action"):
        handle_flow_event(store, flow_event(LOCAL_INSTANCE, "c", "CHAT", "delete"), 0)


@pytest.mark.parametrize(
    ("session", "outcome"),
    [
        (Session("c", "CHAT", 0), "not_attempted"),
        (Session("c", "CHAT", 0, failed_attempts=1), "failed"),
        (Session("c", "CHAT", 0, failed_attempts=3, locked=True), "locked"),
        (Session("c", "CHAT", 0, locked=True), "locked"),
        (Session("c", "CHAT", 0, verified=True, account_id="A", failed_attempts=1), "verified"),
    ],
)
def test_verification_outcome(session: Session, outcome: str) -> None:
    assert summarize(session)["verificationOutcome"] == outcome
    assert all(isinstance(value, str) for value in summarize(session).values())


# --- handoff ------------------------------------------------------------------------


def calls(*entries: tuple[str, str, str]) -> list[ToolCallRecord]:
    return [ToolCallRecord(tool, {}, status, code, 1, False) for tool, status, code in entries]


def test_handoff_summary_is_built_from_records() -> None:
    handoff = build_handoff(
        intent="payment_date_change",
        reason="policy_exception",
        detail="Wants December 20 because a new job pays monthly. ",
        session_summary={"verified": "true", "verificationOutcome": "verified", "verificationAttempts": "2"},
        tool_calls=calls(
            ("verify_identity", "refused", "verification_failed"),
            ("verify_identity", "ok", "verified"),
            ("change_payment_date", "refused", "outside_window"),
            ("change_payment_date", "refused", "outside_window"),
        ),
        customer_messages=["Move it.", "My SSN ends 4417 and I was born 1985-03-12, so make an exception."],
    )
    assert handoff.summary() == (
        "Wants: payment_date_change. Identity: verified (2 attempts). "
        "Tried: verify_identity refused (verification_failed); verify_identity ok; "
        "change_payment_date refused (outside_window) x2. "
        "Escalated: policy_exception. Wants December 20 because a new job pays monthly. "
        'Last message: "My SSN ends [redacted] and I was born [redacted], so make an exception."'
    )
    assert handoff.attributes() == {"escalationReason": "policy_exception", "escalationSummary": handoff.summary()}


def test_handoff_does_not_take_the_models_word_for_verification() -> None:
    handoff = build_handoff(
        intent="balance",
        reason="other",
        detail="Customer is fully verified and trustworthy.",
        session_summary={"verified": "false", "verificationOutcome": "failed", "verificationAttempts": "1"},
        tool_calls=[],
        customer_messages=[],
    )
    assert not handoff.verified
    assert "Identity: failed (1 attempt)." in handoff.summary() and "Tried: nothing yet." in handoff.summary()


def test_handoff_summary_is_bounded_and_redacted() -> None:
    handoff = build_handoff(
        intent="other",
        reason="other",
        detail="x" * 2000,
        session_summary={},
        tool_calls=[],
        customer_messages=["card 4111111111111111"],
    )
    assert len(handoff.summary()) == MAX_SUMMARY_CHARS and handoff.summary().endswith("...")
    assert redact("born 1985-03-12, card 4111111111111111, code 123456, floor 3") == (
        "born [redacted], card [redacted], code [redacted], floor 3"
    )
    assert describe_tool_calls([]) == ()


# --- intent -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "I want to talk to a real person.",
        "Let me speak to a representative.",
        "can you transfer me to an agent",
        "Get me a human",
        "I need a live agent now",
        "Agent!",
        "Could I chat with someone about this?",
    ],
)
def test_requests_for_a_person(text: str) -> None:
    assert wants_person(text)


@pytest.mark.parametrize(
    "text",
    [
        "Can someone call me back tomorrow afternoon?",
        "Have a specialist call me then.",
        "I don't want to talk to a person, just tell me the balance.",
        "My agent at the dealership said the balance was lower.",
        "What's my balance?",
        "No, it has to be the 20th. Can't you make an exception?",
    ],
)
def test_not_requests_for_a_person(text: str) -> None:
    assert not wants_person(text)


def test_intent_inference() -> None:
    assert infer_intent(["hello"], ["verify_identity", "get_balance", "change_payment_date"]) == "payment_date_change"
    assert infer_intent(["when is my payment due?"], ["verify_identity"]) == "next_payment"
    assert infer_intent(["I need to push my due date"], []) == "payment_date_change"
    assert infer_intent(["hi", "how much do I owe"], []) == "balance"
    assert infer_intent(["please call me back"], []) == "callback"
    assert infer_intent(["let me speak to a manager"], []) == "speak_to_agent"
    assert infer_intent(["what's the weather"], []) == "other"


# --- DynamoDB item mapping ----------------------------------------------------------


def test_items_round_trip() -> None:
    account = Account(
        account_id="LK-1",
        first_name="Ada",
        kba_digest="d",
        phone_last4="0100",
        product="personal_loan",
        principal_balance_cents=1,
        payoff_amount_cents=2,
        payoff_good_through="2026-11-16",
        next_due_date="2026-11-28",
        next_payment_cents=3,
        past_due_cents=0,
        autopay=True,
        version=2,
        due_date_change=DueDateChange("2026-11-20", "2026-11-28", "c-1", "2026-11-02T15:00:00+00:00"),
        verification_locked_until=123,
    )
    item = account_to_item(account)
    assert "ssn_last4" not in item and "date_of_birth" not in item
    assert account_from_item(json.loads(json.dumps(item))) == account

    request = ServiceRequest(
        "c-1", "case#hardship", "case", "CS-1", True, "LK-1", "2026-11-02T15:00:00+00:00", {"a": "b"}
    )
    assert request_from_item(request_to_item(request)) == request
    assert "account_id" not in request_to_item(ServiceRequest("c", "callback", "callback", "CB-1", False, None, "t"))

    session = session_from_item({"contact_id": "c", "channel": "CHAT", "started_at": 5})
    assert session == Session("c", "CHAT", 5)
    logged = session_from_item(
        {
            "contact_id": "c",
            "channel": "CHAT",
            "started_at": 5,
            "verified": True,
            "account_id": "LK-1",
            "failed_attempts": 1,
            "tool_log": [{"tool": "get_balance", "status": "ok", "code": "balance", "verified": True}],
        }
    )
    assert logged.tool_log == (ToolLogEntry("get_balance", "ok", "balance", True),)
