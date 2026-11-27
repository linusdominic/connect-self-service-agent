"""The records the tool layer reads and writes."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class DueDateChange:
    """The one due-date change a billing cycle may carry."""

    original_due_date: str
    new_due_date: str
    contact_id: str
    changed_at: str


@dataclass(frozen=True)
class Account:
    account_id: str
    first_name: str
    # HMAC of the knowledge answers (last four of SSN, date of birth). Never the answers.
    kba_digest: str
    phone_last4: str
    product: str
    principal_balance_cents: int
    payoff_amount_cents: int
    payoff_good_through: str
    next_due_date: str
    next_payment_cents: int
    past_due_cents: int
    autopay: bool
    version: int
    due_date_change: DueDateChange | None = None
    # Epoch seconds. Set when a contact is locked out, so a new contact cannot start over.
    verification_locked_until: int = 0


@dataclass(frozen=True)
class ToolLogEntry:
    """One tool invocation as the tool layer saw it."""

    tool: str
    status: str
    code: str
    verified: bool


@dataclass(frozen=True)
class Session:
    """Verification state and tool history for one contact, keyed by contact id."""

    contact_id: str
    channel: str
    started_at: int
    verified: bool = False
    account_id: str | None = None
    verification_method: str | None = None
    failed_attempts: int = 0
    locked: bool = False
    otp_digest: str | None = None
    otp_account_id: str | None = None
    otp_expires_at: int = 0
    otp_sends: int = 0
    tool_log: tuple[ToolLogEntry, ...] = ()


@dataclass(frozen=True)
class ServiceRequest:
    """A callback or a case opened during a contact. One per (contact, key)."""

    contact_id: str
    key: str
    kind: str
    request_id: str
    verified: bool
    account_id: str | None
    created_at: str
    details: dict[str, str] = field(default_factory=dict)
