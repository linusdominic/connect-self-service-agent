"""DynamoDB implementation of `Store`.

Three tables: accounts (the servicing system of record, keyed by account_id), sessions
(one item per contact, keyed by contact_id, expired by TTL) and requests (callbacks and
cases, keyed by contact_id and request_key). Every write that can race is conditional.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from botocore.exceptions import ClientError

from .records import Account, DueDateChange, ServiceRequest, Session, ToolLogEntry

SESSION_TTL_SECONDS = 24 * 60 * 60


def _is_condition_failure(exc: ClientError) -> bool:
    return bool(exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException")


def account_to_item(account: Account) -> dict[str, Any]:
    item: dict[str, Any] = {
        "account_id": account.account_id,
        "first_name": account.first_name,
        "kba_digest": account.kba_digest,
        "phone_last4": account.phone_last4,
        "product": account.product,
        "principal_balance_cents": account.principal_balance_cents,
        "payoff_amount_cents": account.payoff_amount_cents,
        "payoff_good_through": account.payoff_good_through,
        "next_due_date": account.next_due_date,
        "next_payment_cents": account.next_payment_cents,
        "past_due_cents": account.past_due_cents,
        "autopay": account.autopay,
        "record_version": account.version,
        "verification_locked_until": account.verification_locked_until,
    }
    if account.due_date_change is not None:
        item["due_date_change"] = _change_to_map(account.due_date_change)
    return item


def _change_to_map(change: DueDateChange) -> dict[str, str]:
    return {
        "original_due_date": change.original_due_date,
        "new_due_date": change.new_due_date,
        "contact_id": change.contact_id,
        "changed_at": change.changed_at,
    }


def account_from_item(item: dict[str, Any]) -> Account:
    change = item.get("due_date_change")
    return Account(
        account_id=str(item["account_id"]),
        first_name=str(item["first_name"]),
        kba_digest=str(item["kba_digest"]),
        phone_last4=str(item["phone_last4"]),
        product=str(item["product"]),
        principal_balance_cents=int(item["principal_balance_cents"]),
        payoff_amount_cents=int(item["payoff_amount_cents"]),
        payoff_good_through=str(item["payoff_good_through"]),
        next_due_date=str(item["next_due_date"]),
        next_payment_cents=int(item["next_payment_cents"]),
        past_due_cents=int(item["past_due_cents"]),
        autopay=bool(item["autopay"]),
        version=int(item["record_version"]),
        due_date_change=DueDateChange(**{k: str(v) for k, v in change.items()}) if change else None,
        verification_locked_until=int(item.get("verification_locked_until", 0)),
    )


def session_from_item(item: dict[str, Any]) -> Session:
    return Session(
        contact_id=str(item["contact_id"]),
        channel=str(item["channel"]),
        started_at=int(item["started_at"]),
        verified=bool(item.get("verified", False)),
        account_id=str(item["account_id"]) if item.get("account_id") else None,
        verification_method=str(item["verification_method"]) if item.get("verification_method") else None,
        failed_attempts=int(item.get("failed_attempts", 0)),
        locked=bool(item.get("locked", False)),
        otp_digest=str(item["otp_digest"]) if item.get("otp_digest") else None,
        otp_account_id=str(item["otp_account_id"]) if item.get("otp_account_id") else None,
        otp_expires_at=int(item.get("otp_expires_at", 0)),
        otp_sends=int(item.get("otp_sends", 0)),
        tool_log=tuple(
            ToolLogEntry(
                tool=str(e["tool"]),
                status=str(e["status"]),
                code=str(e["code"]),
                verified=bool(e["verified"]),
            )
            for e in item.get("tool_log", [])
        ),
    )


def request_to_item(request: ServiceRequest) -> dict[str, Any]:
    item: dict[str, Any] = {
        "contact_id": request.contact_id,
        "request_key": request.key,
        "kind": request.kind,
        "request_id": request.request_id,
        "verified": request.verified,
        "created_at": request.created_at,
        "details": dict(request.details),
    }
    if request.account_id is not None:
        item["account_id"] = request.account_id
    return item


def request_from_item(item: dict[str, Any]) -> ServiceRequest:
    return ServiceRequest(
        contact_id=str(item["contact_id"]),
        key=str(item["request_key"]),
        kind=str(item["kind"]),
        request_id=str(item["request_id"]),
        verified=bool(item["verified"]),
        account_id=str(item["account_id"]) if item.get("account_id") else None,
        created_at=str(item["created_at"]),
        details={str(k): str(v) for k, v in item.get("details", {}).items()},
    )


class DynamoStore:
    def __init__(self, resource: Any, *, accounts_table: str, sessions_table: str, requests_table: str) -> None:
        self._accounts = resource.Table(accounts_table)
        self._sessions = resource.Table(sessions_table)
        self._requests = resource.Table(requests_table)

    # --- accounts ---

    def put_account(self, account: Account) -> None:
        self._accounts.put_item(Item=account_to_item(account))

    def get_account(self, account_id: str) -> Account | None:
        item = self._accounts.get_item(Key={"account_id": account_id}, ConsistentRead=True).get("Item")
        return account_from_item(item) if item else None

    def lock_account(self, account_id: str, until: int) -> None:
        try:
            self._accounts.update_item(
                Key={"account_id": account_id},
                UpdateExpression="SET verification_locked_until = :until",
                ConditionExpression="attribute_exists(account_id)",
                ExpressionAttributeValues={":until": until},
            )
        except ClientError as exc:
            if not _is_condition_failure(exc):
                raise

    def apply_due_date_change(self, account: Account, change: DueDateChange) -> bool:
        try:
            self._accounts.update_item(
                Key={"account_id": account.account_id},
                UpdateExpression=(
                    "SET next_due_date = :new, due_date_change = :change, record_version = record_version + :one"
                ),
                ConditionExpression="record_version = :expected",
                ExpressionAttributeValues={
                    ":new": change.new_due_date,
                    ":change": _change_to_map(change),
                    ":one": 1,
                    ":expected": account.version,
                },
            )
        except ClientError as exc:
            if _is_condition_failure(exc):
                return False
            raise
        return True

    # --- sessions ---

    def get_session(self, contact_id: str) -> Session | None:
        item = self._sessions.get_item(Key={"contact_id": contact_id}, ConsistentRead=True).get("Item")
        return session_from_item(item) if item else None

    def create_session(self, contact_id: str, channel: str, now: int) -> Session:
        try:
            self._sessions.put_item(
                Item={
                    "contact_id": contact_id,
                    "channel": channel,
                    "started_at": now,
                    "expires_at": now + SESSION_TTL_SECONDS,
                },
                ConditionExpression="attribute_not_exists(contact_id)",
            )
        except ClientError as exc:
            if not _is_condition_failure(exc):
                raise
        session = self.get_session(contact_id)
        if session is None:
            raise LookupError(f"session {contact_id} vanished after create")
        return session

    def _update_session(self, contact_id: str, expression: str, values: dict[str, Any]) -> dict[str, Any]:
        response = self._sessions.update_item(
            Key={"contact_id": contact_id},
            UpdateExpression=expression,
            ConditionExpression="attribute_exists(contact_id)",
            ExpressionAttributeValues=values,
            ReturnValues="UPDATED_NEW",
        )
        attributes: dict[str, Any] = response.get("Attributes", {})
        return attributes

    def record_failed_attempt(self, contact_id: str) -> int:
        updated = self._update_session(contact_id, "ADD failed_attempts :one", {":one": 1})
        value = updated["failed_attempts"]
        assert isinstance(value, int | Decimal)
        return int(value)

    def lock_session(self, contact_id: str) -> None:
        self._update_session(contact_id, "SET locked = :true", {":true": True})

    def mark_verified(self, contact_id: str, account_id: str, method: str) -> None:
        self._update_session(
            contact_id,
            "SET verified = :true, account_id = :account, verification_method = :method "
            "REMOVE otp_digest, otp_account_id, otp_expires_at",
            {":true": True, ":account": account_id, ":method": method},
        )

    def store_one_time_code(self, contact_id: str, account_id: str, digest: str, expires_at: int) -> None:
        self._update_session(
            contact_id,
            "SET otp_digest = :digest, otp_account_id = :account, otp_expires_at = :expires ADD otp_sends :one",
            {":digest": digest, ":account": account_id, ":expires": expires_at, ":one": 1},
        )

    def append_tool_log(self, contact_id: str, entry: ToolLogEntry) -> None:
        self._update_session(
            contact_id,
            "SET tool_log = list_append(if_not_exists(tool_log, :empty), :entry)",
            {
                ":empty": [],
                ":entry": [
                    {
                        "tool": entry.tool,
                        "status": entry.status,
                        "code": entry.code,
                        "verified": entry.verified,
                    }
                ],
            },
        )

    # --- requests ---

    def put_request_if_absent(self, request: ServiceRequest) -> tuple[ServiceRequest, bool]:
        try:
            self._requests.put_item(
                Item=request_to_item(request),
                ConditionExpression="attribute_not_exists(contact_id)",
            )
        except ClientError as exc:
            if not _is_condition_failure(exc):
                raise
            item = self._requests.get_item(
                Key={"contact_id": request.contact_id, "request_key": request.key}, ConsistentRead=True
            ).get("Item")
            if item is None:
                raise LookupError("request vanished after a failed conditional put") from exc
            return request_from_item(item), False
        return request, True

    def list_requests(self, contact_id: str) -> list[ServiceRequest]:
        response = self._requests.query(
            KeyConditionExpression="contact_id = :contact",
            ExpressionAttributeValues={":contact": contact_id},
            ConsistentRead=True,
        )
        return [request_from_item(item) for item in response.get("Items", [])]
