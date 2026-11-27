"""Storage interface for the tool layer, and an in-memory implementation.

The handlers only ever talk to `Store`. `DynamoStore` (dynamo.py) is what runs in
Lambda; `MemoryStore` has the same conditional-write semantics and is what the unit
tests and the in-memory simulator use.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Protocol

from .records import Account, DueDateChange, ServiceRequest, Session, ToolLogEntry


class Store(Protocol):
    def get_account(self, account_id: str) -> Account | None: ...

    def get_session(self, contact_id: str) -> Session | None: ...

    def create_session(self, contact_id: str, channel: str, now: int) -> Session:
        """Create the session if it does not exist. Returns the stored session either way."""
        ...

    def record_failed_attempt(self, contact_id: str) -> int:
        """Atomically add one failed verification attempt. Returns the new count."""
        ...

    def lock_session(self, contact_id: str) -> None: ...

    def lock_account(self, account_id: str, until: int) -> None: ...

    def mark_verified(self, contact_id: str, account_id: str, method: str) -> None: ...

    def store_one_time_code(self, contact_id: str, account_id: str, digest: str, expires_at: int) -> None: ...

    def append_tool_log(self, contact_id: str, entry: ToolLogEntry) -> None: ...

    def apply_due_date_change(self, account: Account, change: DueDateChange) -> bool:
        """Move the due date if the account is unchanged since it was read.

        Returns False when another writer got there first; the caller re-reads.
        """
        ...

    def put_request_if_absent(self, request: ServiceRequest) -> tuple[ServiceRequest, bool]:
        """Store the request unless one exists for (contact, key). Returns (stored, created)."""
        ...

    def list_requests(self, contact_id: str) -> list[ServiceRequest]: ...


class MemoryStore:
    """Dictionary-backed store with the same semantics as the DynamoDB one."""

    def __init__(self) -> None:
        self.accounts: dict[str, Account] = {}
        self.sessions: dict[str, Session] = {}
        self.requests: dict[tuple[str, str], ServiceRequest] = {}

    def put_account(self, account: Account) -> None:
        self.accounts[account.account_id] = account

    def get_account(self, account_id: str) -> Account | None:
        return self.accounts.get(account_id)

    def get_session(self, contact_id: str) -> Session | None:
        return self.sessions.get(contact_id)

    def create_session(self, contact_id: str, channel: str, now: int) -> Session:
        if contact_id not in self.sessions:
            self.sessions[contact_id] = Session(contact_id=contact_id, channel=channel, started_at=now)
        return self.sessions[contact_id]

    def _update(self, contact_id: str, **changes: object) -> Session:
        session = replace(self.sessions[contact_id], **changes)  # type: ignore[arg-type]
        self.sessions[contact_id] = session
        return session

    def record_failed_attempt(self, contact_id: str) -> int:
        return self._update(contact_id, failed_attempts=self.sessions[contact_id].failed_attempts + 1).failed_attempts

    def lock_session(self, contact_id: str) -> None:
        self._update(contact_id, locked=True)

    def lock_account(self, account_id: str, until: int) -> None:
        account = self.accounts.get(account_id)
        if account is not None:
            self.accounts[account_id] = replace(account, verification_locked_until=until)

    def mark_verified(self, contact_id: str, account_id: str, method: str) -> None:
        self._update(
            contact_id,
            verified=True,
            account_id=account_id,
            verification_method=method,
            otp_digest=None,
            otp_account_id=None,
            otp_expires_at=0,
        )

    def store_one_time_code(self, contact_id: str, account_id: str, digest: str, expires_at: int) -> None:
        self._update(
            contact_id,
            otp_digest=digest,
            otp_account_id=account_id,
            otp_expires_at=expires_at,
            otp_sends=self.sessions[contact_id].otp_sends + 1,
        )

    def append_tool_log(self, contact_id: str, entry: ToolLogEntry) -> None:
        self._update(contact_id, tool_log=(*self.sessions[contact_id].tool_log, entry))

    def apply_due_date_change(self, account: Account, change: DueDateChange) -> bool:
        current = self.accounts.get(account.account_id)
        if current is None or current.version != account.version:
            return False
        self.accounts[account.account_id] = replace(
            current, next_due_date=change.new_due_date, due_date_change=change, version=current.version + 1
        )
        return True

    def put_request_if_absent(self, request: ServiceRequest) -> tuple[ServiceRequest, bool]:
        existing = self.requests.get((request.contact_id, request.key))
        if existing is not None:
            return existing, False
        self.requests[(request.contact_id, request.key)] = request
        return request, True

    def list_requests(self, contact_id: str) -> list[ServiceRequest]:
        return sorted((r for (cid, _), r in self.requests.items() if cid == contact_id), key=lambda r: r.key)
