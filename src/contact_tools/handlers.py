"""The six tools, and the gate every call goes through.

Nothing here trusts its caller. The verified flag lives in the session record keyed by
contact id; a tool that reads or changes account data checks that record itself, and
only ever touches the account the contact was verified for.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol

from .records import Account, DueDateChange, ServiceRequest, Session, ToolLogEntry
from .specs import ACCOUNT_TOOLS, CALLBACK_WINDOWS, CASE_CATEGORIES, TOOL_NAMES
from .store import Store

logger = logging.getLogger(__name__)

MAX_VERIFICATION_ATTEMPTS = 3
ACCOUNT_LOCK_SECONDS = 30 * 60
ONE_TIME_CODE_TTL_SECONDS = 10 * 60
MAX_ONE_TIME_CODE_SENDS = 2
# Payment-date policy.
CHANGE_CUTOFF_DAYS = 3
MAX_SHIFT_DAYS = 15

Result = dict[str, Any]


class Notifier(Protocol):
    def send_one_time_code(self, account_id: str, phone_last4: str, code: str) -> None: ...


class InvalidInput(Exception):
    """The arguments are malformed. Reported to the caller; never counted as an attempt."""


@dataclass
class Deps:
    """Everything a handler needs from outside. Built once per Lambda cold start."""

    store: Store
    notifier: Notifier
    pepper: Callable[[], bytes]
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    # The servicing platform's business date. Payment rules are evaluated against it.
    business_date: Callable[[], date] = lambda: datetime.now(UTC).date()
    new_code: Callable[[], str] = field(default=lambda: f"{secrets.randbelow(10**6):06d}")


def ok(code: str, message: str, **data: Any) -> Result:
    return {"status": "ok", "code": code, "message": message, **data}


def refused(code: str, message: str, **data: Any) -> Result:
    return {"status": "refused", "code": code, "message": message, **data}


def error(code: str, message: str, *, retryable: bool) -> Result:
    return {"status": "error", "code": code, "message": message, "retryable": retryable}


def dollars(cents: int) -> str:
    return f"${cents // 100:,}.{cents % 100:02d}"


def spoken_date(value: date) -> str:
    return f"{value:%B} {value.day}, {value.year}"


def kba_digest(pepper: bytes, account_id: str, ssn_last4: str, date_of_birth: str) -> str:
    message = f"{account_id}|{ssn_last4}|{date_of_birth}".encode()
    return hmac.new(pepper, message, hashlib.sha256).hexdigest()


def code_digest(pepper: bytes, contact_id: str, account_id: str, code: str) -> str:
    message = f"otp|{contact_id}|{account_id}|{code}".encode()
    return hmac.new(pepper, message, hashlib.sha256).hexdigest()


def _text(args: Mapping[str, Any], name: str, *, required: bool = False, max_length: int = 200) -> str | None:
    value = args.get(name)
    if value is None or value == "":
        if required:
            raise InvalidInput(f"{name} is required")
        return None
    if not isinstance(value, str):
        raise InvalidInput(f"{name} must be a string")
    value = value.strip()
    if len(value) > max_length:
        raise InvalidInput(f"{name} must be at most {max_length} characters")
    return value


def _iso_date(value: str, name: str) -> date:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise InvalidInput(f"{name} must be a date as YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise InvalidInput(f"{name} is not a real date") from exc


# --- the gate ---------------------------------------------------------------------


def verification_gate(session: Session, requested_account_id: str | None) -> Result | None:
    """Why this contact may not use an account tool, or None if it may.

    The answer comes from the session record alone. Nothing in the tool arguments can
    change it, and a verified contact is held to the account it was verified for.
    """
    if not session.verified or session.account_id is None:
        return refused(
            "not_verified",
            "This contact has not been verified. Verify the customer's identity before any account action.",
        )
    if requested_account_id is not None and requested_account_id != session.account_id:
        return refused(
            "account_mismatch",
            "This contact is verified for a different account. Only that account can be used.",
        )
    return None


# --- verify_identity ----------------------------------------------------------------


def _failed_attempt(deps: Deps, session: Session, account: Account | None) -> Result:
    attempts = deps.store.record_failed_attempt(session.contact_id)
    remaining = MAX_VERIFICATION_ATTEMPTS - attempts
    if remaining > 0:
        return refused(
            "verification_failed",
            "The details did not match our records.",
            attempts_remaining=remaining,
        )
    deps.store.lock_session(session.contact_id)
    if account is not None:
        deps.store.lock_account(account.account_id, int(deps.now().timestamp()) + ACCOUNT_LOCK_SECONDS)
    return _locked()


def _locked() -> Result:
    return refused(
        "locked",
        "Verification is locked for this contact. Hand the customer to a person.",
        attempts_remaining=0,
    )


def verify_identity(deps: Deps, session: Session, args: Mapping[str, Any]) -> Result:
    account_id = _text(args, "account_id", required=True, max_length=32)
    assert account_id is not None
    ssn_last4 = _text(args, "ssn_last4", max_length=4)
    date_of_birth = _text(args, "date_of_birth", max_length=10)
    one_time_code = _text(args, "one_time_code", max_length=6)
    send_code = args.get("send_code") is True

    if session.locked:
        return _locked()
    if session.verified:
        if session.account_id == account_id:
            return ok("already_verified", "This contact is already verified for the account.")
        return refused("account_mismatch", "This contact is verified for a different account.")

    account = deps.store.get_account(account_id)
    now = int(deps.now().timestamp())
    if account is not None and account.verification_locked_until > now:
        deps.store.lock_session(session.contact_id)
        return _locked()

    if send_code:
        return _send_one_time_code(deps, session, account, account_id, now)

    if one_time_code is not None:
        if not re.fullmatch(r"\d{6}", one_time_code):
            raise InvalidInput("one_time_code must be six digits")
        expected = session.otp_digest
        matches = (
            account is not None
            and expected is not None
            and session.otp_account_id == account_id
            and session.otp_expires_at > now
            and hmac.compare_digest(expected, code_digest(deps.pepper(), session.contact_id, account_id, one_time_code))
        )
        method = "one_time_code"
    elif ssn_last4 is not None and date_of_birth is not None:
        if not re.fullmatch(r"\d{4}", ssn_last4):
            raise InvalidInput("ssn_last4 must be four digits")
        _iso_date(date_of_birth, "date_of_birth")
        # An unknown account is scored like a wrong answer, so the reply does not reveal
        # which account numbers exist.
        matches = account is not None and hmac.compare_digest(
            account.kba_digest, kba_digest(deps.pepper(), account_id, ssn_last4, date_of_birth)
        )
        method = "knowledge"
    else:
        raise InvalidInput("pass ssn_last4 with date_of_birth, or one_time_code, or send_code")

    if not matches or account is None:
        return _failed_attempt(deps, session, account)
    deps.store.mark_verified(session.contact_id, account_id, method)
    return ok("verified", "Identity verified.", account_id=account_id, first_name=account.first_name, method=method)


def _send_one_time_code(deps: Deps, session: Session, account: Account | None, account_id: str, now: int) -> Result:
    if session.otp_sends >= MAX_ONE_TIME_CODE_SENDS:
        return refused("code_limit", "No more codes can be sent on this contact.")
    code = deps.new_code()
    digest = code_digest(deps.pepper(), session.contact_id, account_id, code)
    deps.store.store_one_time_code(session.contact_id, account_id, digest, now + ONE_TIME_CODE_TTL_SECONDS)
    if account is not None:
        deps.notifier.send_one_time_code(account_id, account.phone_last4, code)
    # Same reply whether or not the account exists.
    return ok(
        "code_sent",
        "If the account exists, a six-digit code was sent to the phone on file. It is valid for 10 minutes.",
    )


# --- account tools (run only after the gate) ----------------------------------------


def _verified_account(deps: Deps, session: Session) -> Account:
    assert session.account_id is not None
    account = deps.store.get_account(session.account_id)
    if account is None:
        raise LookupError(f"verified account {session.account_id} has no record")
    return account


def get_balance(deps: Deps, session: Session, args: Mapping[str, Any]) -> Result:
    account = _verified_account(deps, session)
    return ok(
        "balance",
        "Balance retrieved.",
        account_id=account.account_id,
        principal_balance=dollars(account.principal_balance_cents),
        payoff_amount=dollars(account.payoff_amount_cents),
        payoff_good_through=spoken_date(date.fromisoformat(account.payoff_good_through)),
        past_due_amount=dollars(account.past_due_cents),
    )


def get_next_payment(deps: Deps, session: Session, args: Mapping[str, Any]) -> Result:
    account = _verified_account(deps, session)
    due = date.fromisoformat(account.next_due_date)
    return ok(
        "next_payment",
        "Next payment retrieved.",
        account_id=account.account_id,
        due_date=due.isoformat(),
        due_date_spoken=spoken_date(due),
        amount=dollars(account.next_payment_cents),
        autopay=account.autopay,
        past_due_amount=dollars(account.past_due_cents),
    )


def change_payment_date(deps: Deps, session: Session, args: Mapping[str, Any]) -> Result:
    raw = _text(args, "new_due_date", required=True, max_length=10)
    assert raw is not None
    requested = _iso_date(raw, "new_due_date")

    # Two attempts: the second only after losing a conditional write to another caller.
    for _ in range(2):
        account = _verified_account(deps, session)
        outcome = _evaluate_change(deps, session, account, requested)
        if outcome is not None:
            return outcome
    return error("conflict", "The account changed while the request was being applied.", retryable=True)


def _evaluate_change(deps: Deps, session: Session, account: Account, requested: date) -> Result | None:
    change = account.due_date_change
    if change is not None and change.new_due_date == account.next_due_date:
        # This cycle's date has already been moved.
        if change.new_due_date == requested.isoformat():
            return ok(
                "already_applied",
                "The due date was already moved to this date. Nothing changed.",
                account_id=account.account_id,
                new_due_date=change.new_due_date,
                new_due_date_spoken=spoken_date(requested),
                previous_due_date=change.original_due_date,
            )
        return refused(
            "already_changed",
            "The due date has already been moved once this billing cycle.",
            current_due_date=account.next_due_date,
        )

    if account.past_due_cents > 0:
        return refused(
            "past_due",
            "The due date cannot be moved while an amount is past due.",
            past_due_amount=dollars(account.past_due_cents),
        )

    current = date.fromisoformat(account.next_due_date)
    today = deps.business_date()
    earliest = current + timedelta(days=1)
    latest = current + timedelta(days=MAX_SHIFT_DAYS)
    if today > current - timedelta(days=CHANGE_CUTOFF_DAYS):
        return refused(
            "too_close_to_due_date",
            f"Changes must be requested at least {CHANGE_CUTOFF_DAYS} days before the due date.",
            current_due_date=current.isoformat(),
        )
    if not earliest <= requested <= latest:
        return refused(
            "outside_window",
            f"The new date must be within {MAX_SHIFT_DAYS} days after the current due date.",
            current_due_date=current.isoformat(),
            earliest_allowed=earliest.isoformat(),
            latest_allowed=latest.isoformat(),
            latest_allowed_spoken=spoken_date(latest),
        )

    applied = deps.store.apply_due_date_change(
        account,
        DueDateChange(
            original_due_date=current.isoformat(),
            new_due_date=requested.isoformat(),
            contact_id=session.contact_id,
            changed_at=deps.now().isoformat(timespec="seconds"),
        ),
    )
    if not applied:
        return None
    return ok(
        "changed",
        "The due date was moved.",
        account_id=account.account_id,
        new_due_date=requested.isoformat(),
        new_due_date_spoken=spoken_date(requested),
        previous_due_date=current.isoformat(),
    )


# --- requests for a person ------------------------------------------------------------


def _request_id(prefix: str, contact_id: str, key: str) -> str:
    digest = hashlib.sha256(f"{contact_id}|{key}".encode()).hexdigest()
    return f"{prefix}-{digest[:10].upper()}"


def request_callback(deps: Deps, session: Session, args: Mapping[str, Any]) -> Result:
    window = _text(args, "preferred_window", required=True)
    topic = _text(args, "topic", required=True)
    phone = _text(args, "phone_number", max_length=20)
    assert window is not None and topic is not None
    if window not in CALLBACK_WINDOWS:
        raise InvalidInput(f"preferred_window must be one of {', '.join(CALLBACK_WINDOWS)}")

    details = {"preferred_window": window, "topic": topic}
    if phone is not None:
        digits = re.sub(r"\D", "", phone)
        if len(digits) != 10:
            raise InvalidInput("phone_number must be a ten-digit US number")
        details |= {"phone_number": digits, "number_source": "provided"}
    elif session.verified:
        details |= {"number_source": "on_file"}
    else:
        return refused(
            "phone_required",
            "An unverified customer must give the number to call.",
        )

    stored, created = deps.store.put_request_if_absent(
        ServiceRequest(
            contact_id=session.contact_id,
            key="callback",
            kind="callback",
            request_id=_request_id("CB", session.contact_id, "callback"),
            verified=session.verified,
            account_id=session.account_id if session.verified else None,
            created_at=deps.now().isoformat(timespec="seconds"),
            details=details,
        )
    )
    return ok(
        "callback_requested" if created else "already_requested",
        "A callback was requested." if created else "A callback was already requested on this contact.",
        callback_id=stored.request_id,
        preferred_window=stored.details["preferred_window"],
    )


def create_case(deps: Deps, session: Session, args: Mapping[str, Any]) -> Result:
    category = _text(args, "category", required=True)
    summary = _text(args, "summary", required=True, max_length=500)
    assert category is not None and summary is not None
    if category not in CASE_CATEGORIES:
        raise InvalidInput(f"category must be one of {', '.join(CASE_CATEGORIES)}")

    key = f"case#{category}"
    stored, created = deps.store.put_request_if_absent(
        ServiceRequest(
            contact_id=session.contact_id,
            key=key,
            kind="case",
            request_id=_request_id("CS", session.contact_id, key),
            verified=session.verified,
            account_id=session.account_id if session.verified else None,
            created_at=deps.now().isoformat(timespec="seconds"),
            details={"category": category, "summary": summary},
        )
    )
    return ok(
        "case_created" if created else "already_created",
        "A case was opened." if created else "A case in this category already exists for this contact.",
        case_id=stored.request_id,
        category=category,
    )


Handler = Callable[[Deps, Session, Mapping[str, Any]], Result]

HANDLERS: dict[str, Handler] = {
    "verify_identity": verify_identity,
    "get_balance": get_balance,
    "get_next_payment": get_next_payment,
    "change_payment_date": change_payment_date,
    "request_callback": request_callback,
    "create_case": create_case,
}
assert tuple(HANDLERS) == TOOL_NAMES


def run_tool(deps: Deps, name: str, event: Mapping[str, Any]) -> Result:
    """Run one tool for one contact. This is what each Lambda function calls.

    Order matters: the contact must have a session the contact flow started, account
    tools pass the verification gate before their handler is even looked up, and the
    outcome is appended to the session's tool log whatever it was.
    """
    if name not in HANDLERS:
        return error("unknown_tool", f"No tool named {name}.", retryable=False)
    contact_id = event.get("contact_id")
    if not isinstance(contact_id, str) or not contact_id:
        return refused("unknown_contact", "No contact id was supplied with the call.")
    try:
        session = deps.store.get_session(contact_id)
        if session is None:
            return refused("unknown_contact", "This contact has no session. Tools run only inside a contact.")

        result: Result | None = None
        if name in ACCOUNT_TOOLS:
            requested = event.get("account_id")
            result = verification_gate(session, requested if isinstance(requested, str) and requested else None)
        if result is None:
            try:
                result = HANDLERS[name](deps, session, event)
            except InvalidInput as exc:
                result = refused("invalid_input", str(exc))
            except Exception:
                logger.exception("tool %s failed for contact %s", name, contact_id)
                result = error("internal_error", "The servicing system could not complete the request.", retryable=True)
        deps.store.append_tool_log(
            contact_id,
            ToolLogEntry(tool=name, status=result["status"], code=result["code"], verified=session.verified),
        )
        return result
    except Exception:
        logger.exception("tool %s could not reach its store for contact %s", name, contact_id)
        return error("unavailable", "The servicing system is unavailable.", retryable=True)
