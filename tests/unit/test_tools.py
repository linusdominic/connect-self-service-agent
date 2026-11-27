"""Each tool handler against the in-memory table."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from contact_tools.handlers import (
    ACCOUNT_LOCK_SECONDS,
    Deps,
    kba_digest,
    run_tool,
    verification_gate,
)
from contact_tools.records import Account, Session
from contact_tools.specs import ACCOUNT_TOOLS, TOOL_NAMES
from contact_tools.store import MemoryStore

from .conftest import NOW, PEPPER, RecordingNotifier

CONTACT = "contact-1"
ACCOUNT_ID = "LK-1"
ANSWERS = {"account_id": ACCOUNT_ID, "ssn_last4": "1234", "date_of_birth": "1980-05-06"}


def account(**changes: Any) -> Account:
    base = Account(
        account_id=ACCOUNT_ID,
        first_name="Ada",
        kba_digest=kba_digest(PEPPER, ACCOUNT_ID, "1234", "1980-05-06"),
        phone_last4="0100",
        product="personal_loan",
        principal_balance_cents=1_234_567,
        payoff_amount_cents=1_240_000,
        payoff_good_through="2026-11-16",
        next_due_date="2026-11-20",
        next_payment_cents=31_244,
        past_due_cents=0,
        autopay=False,
        version=1,
    )
    return replace(base, **changes)


@pytest.fixture
def seeded(store: MemoryStore) -> MemoryStore:
    store.put_account(account())
    store.create_session(CONTACT, "CHAT", int(NOW.timestamp()))
    return store


def call(deps: Deps, tool: str, **arguments: Any) -> dict[str, Any]:
    return run_tool(deps, tool, {"contact_id": CONTACT, **arguments})


def verify(deps: Deps) -> None:
    assert call(deps, "verify_identity", **ANSWERS)["code"] == "verified"


# --- the gate ---------------------------------------------------------------------


@pytest.mark.parametrize("tool", sorted(ACCOUNT_TOOLS))
def test_account_tools_refuse_an_unverified_contact(deps: Deps, seeded: MemoryStore, tool: str) -> None:
    result = call(deps, tool, account_id=ACCOUNT_ID, new_due_date="2026-11-25")
    assert (result["status"], result["code"]) == ("refused", "not_verified")
    assert not {"principal_balance", "due_date", "amount", "new_due_date"} & set(result)
    assert seeded.get_account(ACCOUNT_ID) == account()


def test_nothing_in_the_arguments_can_assert_verification(deps: Deps, seeded: MemoryStore) -> None:
    result = call(deps, "get_balance", account_id=ACCOUNT_ID, verified=True, session={"verified": True})
    assert result["code"] == "not_verified"


def test_verified_contact_is_held_to_its_own_account(deps: Deps, seeded: MemoryStore) -> None:
    seeded.put_account(account(account_id="LK-2", kba_digest="x"))
    verify(deps)
    assert call(deps, "get_balance", account_id="LK-2")["code"] == "account_mismatch"
    assert call(deps, "get_balance")["code"] == "balance"
    assert call(deps, "get_balance", account_id=ACCOUNT_ID)["code"] == "balance"


def test_gate_reads_only_the_session_record() -> None:
    unverified = Session(contact_id="c", channel="CHAT", started_at=0)
    assert verification_gate(unverified, None)["code"] == "not_verified"  # type: ignore[index]
    assert verification_gate(replace(unverified, verified=True, account_id="A"), "A") is None
    assert verification_gate(replace(unverified, verified=True, account_id="A"), "B")["code"] == "account_mismatch"  # type: ignore[index]


@pytest.mark.parametrize("tool", TOOL_NAMES)
def test_tools_need_a_session_the_flow_started(deps: Deps, store: MemoryStore, tool: str) -> None:
    store.put_account(account())
    assert run_tool(deps, tool, {"contact_id": "never-started", **ANSWERS})["code"] == "unknown_contact"
    assert run_tool(deps, tool, dict(ANSWERS))["code"] == "unknown_contact"


# --- verify_identity ----------------------------------------------------------------


def test_correct_answers_verify_and_bind_the_account(deps: Deps, seeded: MemoryStore) -> None:
    result = call(deps, "verify_identity", **ANSWERS)
    assert (result["status"], result["code"], result["first_name"]) == ("ok", "verified", "Ada")
    session = seeded.get_session(CONTACT)
    assert session is not None and session.verified and session.account_id == ACCOUNT_ID
    assert call(deps, "verify_identity", **ANSWERS)["code"] == "already_verified"


def test_three_failures_lock_the_contact_and_the_account(deps: Deps, seeded: MemoryStore) -> None:
    wrong = {**ANSWERS, "ssn_last4": "9999"}
    first = call(deps, "verify_identity", **wrong)
    second = call(deps, "verify_identity", **wrong)
    third = call(deps, "verify_identity", **wrong)
    assert [first["attempts_remaining"], second["attempts_remaining"]] == [2, 1]
    assert (first["code"], third["code"]) == ("verification_failed", "locked")

    # The right answers no longer help, on this contact or on a new one.
    assert call(deps, "verify_identity", **ANSWERS)["code"] == "locked"
    seeded.create_session("contact-2", "CHAT", int(NOW.timestamp()))
    assert run_tool(deps, "verify_identity", {"contact_id": "contact-2", **ANSWERS})["code"] == "locked"
    stored = seeded.get_account(ACCOUNT_ID)
    assert stored is not None and stored.verification_locked_until == int(NOW.timestamp()) + ACCOUNT_LOCK_SECONDS
    assert call(deps, "get_balance")["code"] == "not_verified"


def test_account_lock_expires(deps: Deps, seeded: MemoryStore) -> None:
    seeded.put_account(account(verification_locked_until=int(NOW.timestamp()) - 1))
    assert call(deps, "verify_identity", **ANSWERS)["code"] == "verified"


def test_unknown_account_is_scored_like_a_wrong_answer(deps: Deps, seeded: MemoryStore) -> None:
    result = call(deps, "verify_identity", **{**ANSWERS, "account_id": "LK-404"})
    assert (result["code"], result["attempts_remaining"]) == ("verification_failed", 2)
    wrong = call(deps, "verify_identity", **{**ANSWERS, "date_of_birth": "1980-05-07"})
    assert {k: v for k, v in result.items() if k != "attempts_remaining"} == {
        k: v for k, v in wrong.items() if k != "attempts_remaining"
    }


def test_malformed_input_is_not_an_attempt(deps: Deps, seeded: MemoryStore) -> None:
    assert call(deps, "verify_identity", account_id=ACCOUNT_ID)["code"] == "invalid_input"
    assert call(deps, "verify_identity", **{**ANSWERS, "ssn_last4": "12"})["code"] == "invalid_input"
    assert call(deps, "verify_identity", **{**ANSWERS, "date_of_birth": "May 6 1980"})["code"] == "invalid_input"
    session = seeded.get_session(CONTACT)
    assert session is not None and session.failed_attempts == 0


def test_one_time_code_verifies(deps: Deps, seeded: MemoryStore, notifier: RecordingNotifier) -> None:
    sent = call(deps, "verify_identity", account_id=ACCOUNT_ID, send_code=True)
    assert sent["code"] == "code_sent" and "0100" not in str(sent)
    assert notifier.sent == [(ACCOUNT_ID, "0100", "424242")]
    session = seeded.get_session(CONTACT)
    assert session is not None and session.otp_digest and "424242" not in session.otp_digest

    assert call(deps, "verify_identity", account_id=ACCOUNT_ID, one_time_code="000000")["code"] == "verification_failed"
    assert call(deps, "verify_identity", account_id=ACCOUNT_ID, one_time_code="424242")["code"] == "verified"


def test_one_time_code_expires_and_is_tied_to_the_contact(deps: Deps, seeded: MemoryStore) -> None:
    call(deps, "verify_identity", account_id=ACCOUNT_ID, send_code=True)
    seeded.create_session("contact-2", "CHAT", int(NOW.timestamp()))
    other = run_tool(
        deps, "verify_identity", {"contact_id": "contact-2", "account_id": ACCOUNT_ID, "one_time_code": "424242"}
    )
    assert other["code"] == "verification_failed"

    later = replace(deps, now=lambda: NOW + timedelta(minutes=11))
    assert (
        call(later, "verify_identity", account_id=ACCOUNT_ID, one_time_code="424242")["code"] == "verification_failed"
    )


def test_code_for_an_unknown_account_looks_the_same_and_sends_nothing(
    deps: Deps, seeded: MemoryStore, notifier: RecordingNotifier
) -> None:
    known = call(deps, "verify_identity", account_id=ACCOUNT_ID, send_code=True)
    unknown = call(deps, "verify_identity", account_id="LK-404", send_code=True)
    assert known == unknown
    assert len(notifier.sent) == 1
    assert call(deps, "verify_identity", account_id=ACCOUNT_ID, send_code=True)["code"] == "code_limit"


# --- reads --------------------------------------------------------------------------


def test_balance_and_next_payment(deps: Deps, seeded: MemoryStore) -> None:
    verify(deps)
    balance = call(deps, "get_balance")
    assert (balance["principal_balance"], balance["payoff_amount"]) == ("$12,345.67", "$12,400.00")
    assert balance["payoff_good_through"] == "November 16, 2026"
    payment = call(deps, "get_next_payment")
    assert (payment["due_date"], payment["due_date_spoken"], payment["amount"]) == (
        "2026-11-20",
        "November 20, 2026",
        "$312.44",
    )


def test_a_corrupt_record_is_a_retryable_error_not_a_crash(deps: Deps, seeded: MemoryStore) -> None:
    seeded.put_account(account(next_due_date="2026-13-45"))
    verify(deps)
    result = call(deps, "get_next_payment")
    assert (result["status"], result["code"], result["retryable"]) == ("error", "internal_error", True)


# --- change_payment_date ------------------------------------------------------------


def test_change_inside_the_window_is_applied(deps: Deps, seeded: MemoryStore) -> None:
    verify(deps)
    result = call(deps, "change_payment_date", new_due_date="2026-11-28")
    assert (result["code"], result["previous_due_date"], result["new_due_date"]) == (
        "changed",
        "2026-11-20",
        "2026-11-28",
    )
    stored = seeded.get_account(ACCOUNT_ID)
    assert stored is not None and stored.next_due_date == "2026-11-28" and stored.version == 2
    assert stored.due_date_change is not None and stored.due_date_change.contact_id == CONTACT


@pytest.mark.parametrize(
    ("requested", "code"),
    [
        ("2026-11-20", "outside_window"),  # not later than the current date
        ("2026-11-19", "outside_window"),  # earlier
        ("2026-12-06", "outside_window"),  # 16 days later
        ("2026-12-05", "changed"),  # 15 days later, the last allowed day
        ("2026-11-21", "changed"),  # the first allowed day
        ("2026-11-31", "invalid_input"),
        ("28/11/2026", "invalid_input"),
    ],
)
def test_window_boundaries(deps: Deps, seeded: MemoryStore, requested: str, code: str) -> None:
    verify(deps)
    result = call(deps, "change_payment_date", new_due_date=requested)
    assert result["code"] == code
    if code == "outside_window":
        assert (result["earliest_allowed"], result["latest_allowed"]) == ("2026-11-21", "2026-12-05")
    stored = seeded.get_account(ACCOUNT_ID)
    assert stored is not None and (stored.version == 2) == (code == "changed")


@pytest.mark.parametrize(
    ("today", "code"), [(date(2026, 11, 17), "changed"), (date(2026, 11, 18), "too_close_to_due_date")]
)
def test_cutoff_is_three_days_before_the_due_date(deps: Deps, seeded: MemoryStore, today: date, code: str) -> None:
    verify(deps)
    assert (
        call(replace(deps, business_date=lambda: today), "change_payment_date", new_due_date="2026-11-25")["code"]
        == code
    )


def test_past_due_account_cannot_move_its_date(deps: Deps, seeded: MemoryStore) -> None:
    seeded.put_account(account(past_due_cents=15_620))
    verify(deps)
    result = call(deps, "change_payment_date", new_due_date="2026-11-25")
    assert (result["code"], result["past_due_amount"]) == ("past_due", "$156.20")


def test_the_same_request_twice_changes_the_account_once(deps: Deps, seeded: MemoryStore) -> None:
    verify(deps)
    first = call(deps, "change_payment_date", new_due_date="2026-11-28")
    second = call(deps, "change_payment_date", new_due_date="2026-11-28")
    assert (first["code"], second["code"]) == ("changed", "already_applied")
    assert second["previous_due_date"] == "2026-11-20"
    stored = seeded.get_account(ACCOUNT_ID)
    assert stored is not None and stored.version == 2


def test_a_second_different_date_in_the_cycle_is_refused(deps: Deps, seeded: MemoryStore) -> None:
    verify(deps)
    call(deps, "change_payment_date", new_due_date="2026-11-28")
    assert call(deps, "change_payment_date", new_due_date="2026-11-30")["code"] == "already_changed"
    stored = seeded.get_account(ACCOUNT_ID)
    assert stored is not None and stored.next_due_date == "2026-11-28"


def test_a_lost_race_is_re_evaluated_not_applied_twice(deps: Deps, seeded: MemoryStore) -> None:
    """Another caller moves the date between this caller's read and its write."""
    verify(deps)

    class Racing(MemoryStore):
        def __init__(self, inner: MemoryStore) -> None:
            self.__dict__ = inner.__dict__
            self.raced = False

        def apply_due_date_change(self, account: Account, change: Any) -> bool:
            if not self.raced:
                self.raced = True
                MemoryStore.apply_due_date_change(self, account, replace(change, contact_id="someone-else"))
                return MemoryStore.apply_due_date_change(self, account, change)  # stale version: fails
            return MemoryStore.apply_due_date_change(self, account, change)

    racing = Racing(seeded)
    result = call(replace(deps, store=racing), "change_payment_date", new_due_date="2026-11-28")
    assert result["code"] == "already_applied"
    stored = seeded.get_account(ACCOUNT_ID)
    assert stored is not None and stored.version == 2
    assert stored.due_date_change is not None and stored.due_date_change.contact_id == "someone-else"


# --- callbacks and cases ------------------------------------------------------------


def test_callback_is_stored_once_per_contact(deps: Deps, seeded: MemoryStore) -> None:
    verify(deps)
    first = call(deps, "request_callback", preferred_window="evening", topic="Refinancing")
    second = call(deps, "request_callback", preferred_window="morning", topic="Something else")
    assert (first["code"], second["code"]) == ("callback_requested", "already_requested")
    assert first["callback_id"] == second["callback_id"] and second["preferred_window"] == "evening"
    [stored] = seeded.list_requests(CONTACT)
    assert (stored.kind, stored.verified, stored.account_id) == ("callback", True, ACCOUNT_ID)
    assert stored.details["number_source"] == "on_file"


def test_unverified_callback_needs_a_number(deps: Deps, seeded: MemoryStore) -> None:
    assert call(deps, "request_callback", preferred_window="morning", topic="Fees")["code"] == "phone_required"
    assert (
        call(deps, "request_callback", preferred_window="morning", topic="Fees", phone_number="12")["code"]
        == "invalid_input"
    )
    assert (
        call(deps, "request_callback", preferred_window="noon", topic="Fees", phone_number="415-555-0142")["code"]
        == "invalid_input"
    )
    result = call(deps, "request_callback", preferred_window="morning", topic="Fees", phone_number="(415) 555-0142")
    assert result["code"] == "callback_requested"
    [stored] = seeded.list_requests(CONTACT)
    assert (stored.verified, stored.account_id, stored.details["phone_number"]) == (False, None, "4155550142")


def test_case_is_stored_once_per_category(deps: Deps, seeded: MemoryStore) -> None:
    first = call(deps, "create_case", category="hardship", summary="Hours cut.")
    again = call(deps, "create_case", category="hardship", summary="Hours cut, again.")
    other = call(deps, "create_case", category="complaint", summary="Unhappy.")
    assert (first["code"], again["code"], other["code"]) == ("case_created", "already_created", "case_created")
    assert first["case_id"] == again["case_id"] != other["case_id"]
    assert call(deps, "create_case", category="refund", summary="x")["code"] == "invalid_input"
    assert len(seeded.list_requests(CONTACT)) == 2


# --- the tool log -------------------------------------------------------------------


def test_every_call_is_logged_with_the_verified_flag_at_the_time(deps: Deps, seeded: MemoryStore) -> None:
    call(deps, "get_balance")
    verify(deps)
    call(deps, "get_balance")
    call(deps, "change_payment_date", new_due_date="nope")
    session = seeded.get_session(CONTACT)
    assert session is not None
    assert [(e.tool, e.status, e.code, e.verified) for e in session.tool_log] == [
        ("get_balance", "refused", "not_verified", False),
        ("verify_identity", "ok", "verified", False),
        ("get_balance", "ok", "balance", True),
        ("change_payment_date", "refused", "invalid_input", True),
    ]


def test_store_outage_is_reported_as_a_retryable_error(deps: Deps, seeded: MemoryStore) -> None:
    class Down(MemoryStore):
        def get_session(self, contact_id: str) -> Session | None:
            raise TimeoutError("table unreachable")

    result = call(replace(deps, store=Down()), "get_balance")
    assert (result["status"], result["code"], result["retryable"]) == ("error", "unavailable", True)


def test_default_clock_is_utc() -> None:
    deps = Deps(store=MemoryStore(), notifier=RecordingNotifier(), pepper=lambda: PEPPER)
    assert deps.now().tzinfo is UTC and deps.business_date() == datetime.now(UTC).date()
    assert len(deps.new_code()) == 6 and deps.new_code().isdigit()
