"""What the simulator needs from "Amazon Connect and the AWS account behind it".

Two implementations of one interface:

    EmulatorPlatform   the deployed local stack: the session and tool Lambda functions,
                       the Kinesis stream contact records go to, the S3 bucket chat
                       transcripts go to, and the queue that plays the customer's phone
    MemoryPlatform     the same handlers in-process on a MemoryStore, for unit tests

In both, tools are reached the same way: over MCP, through the gateway, on a connection
bound to one contact id.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from typing import Any, Protocol

from strands.tools.mcp import MCPClient

from contact_tools.dynamo import DynamoStore
from contact_tools.handlers import Deps
from contact_tools.records import Account, ServiceRequest, Session
from contact_tools.session import handle_flow_event
from contact_tools.store import MemoryStore

from .fixtures import BUSINESS_DATE, load_account_fixtures
from .gateway.backends import InProcessBackend, LambdaBackend
from .gateway.server import CONTACT_META_KEY, build_gateway, memory_transport, serve_http
from .records import INITIATION_METHODS, ConnectInstance
from .sandbox import Sandbox

LOCAL_INSTANCE = ConnectInstance(
    account_id="000000000000",
    region="us-east-1",
    instance_id="11111111-2222-4333-8444-555555555555",
    instance_alias="larkfield-servicing",
    queue_id="66666666-7777-4888-8999-000000000000",
    queue_name="servicing-escalations",
)


def flow_event(instance: ConnectInstance, contact_id: str, channel: str, action: str) -> dict[str, Any]:
    """The event Amazon Connect sends a Lambda function invoked from a flow."""
    return {
        "Name": "ContactFlowEvent",
        "Details": {
            "ContactData": {
                "Attributes": {},
                "Channel": channel,
                "ContactId": contact_id,
                "InitialContactId": contact_id,
                "InitiationMethod": INITIATION_METHODS[channel],
                "InstanceARN": instance.arn,
                "PreviousContactId": contact_id,
                "Queue": None,
            },
            "Parameters": {"action": action},
        },
    }


class Platform(Protocol):
    instance: ConnectInstance

    def start_contact(self, contact_id: str, channel: str) -> None: ...

    def summarize_contact(self, contact_id: str) -> dict[str, str]: ...

    def connect_tools(self, contact_id: str) -> MCPClient: ...

    def emit_contact_record(self, record: dict[str, Any]) -> None: ...

    def store_transcript(self, key: str, transcript: dict[str, Any]) -> None: ...

    def read_one_time_code(self, account_id: str) -> str: ...

    def account(self, account_id: str) -> Account | None: ...

    def session(self, contact_id: str) -> Session | None: ...

    def requests(self, contact_id: str) -> list[ServiceRequest]: ...


class _RecordingNotifier:
    def __init__(self) -> None:
        self.codes: dict[str, list[str]] = {}

    def send_one_time_code(self, account_id: str, phone_last4: str, code: str) -> None:
        self.codes.setdefault(account_id, []).append(code)


class MemoryPlatform:
    """Everything in one process. The MCP round trip is real; the transport is in-memory."""

    PEPPER = b"in-memory-pepper"

    def __init__(self) -> None:
        self.instance = LOCAL_INSTANCE
        self.store = MemoryStore()
        for fixture in load_account_fixtures():
            self.store.put_account(fixture.to_account(self.PEPPER))
        self.notifier = _RecordingNotifier()
        self.deps = Deps(
            store=self.store,
            notifier=self.notifier,
            pepper=lambda: self.PEPPER,
            business_date=lambda: date.fromisoformat(BUSINESS_DATE),
        )
        self.gateway = build_gateway(InProcessBackend(self.deps))
        self.contact_records: list[dict[str, Any]] = []
        self.transcripts: dict[str, dict[str, Any]] = {}

    def start_contact(self, contact_id: str, channel: str) -> None:
        handle_flow_event(self.store, flow_event(self.instance, contact_id, channel, "start"), _now())

    def summarize_contact(self, contact_id: str) -> dict[str, str]:
        return handle_flow_event(self.store, flow_event(self.instance, contact_id, "CHAT", "summary"), _now())

    def connect_tools(self, contact_id: str) -> MCPClient:
        return MCPClient(lambda: memory_transport(self.gateway), meta={CONTACT_META_KEY: contact_id})

    def emit_contact_record(self, record: dict[str, Any]) -> None:
        self.contact_records.append(record)

    def store_transcript(self, key: str, transcript: dict[str, Any]) -> None:
        self.transcripts[key] = transcript

    def read_one_time_code(self, account_id: str) -> str:
        codes = self.notifier.codes.get(account_id)
        if not codes:
            raise LookupError(f"no one-time code was sent for {account_id}")
        return codes[-1]

    def account(self, account_id: str) -> Account | None:
        return self.store.get_account(account_id)

    def session(self, contact_id: str) -> Session | None:
        return self.store.get_session(contact_id)

    def requests(self, contact_id: str) -> list[ServiceRequest]:
        return self.store.list_requests(contact_id)


class EmulatorPlatform:
    """The deployed local stack. Built by `open_emulator_platform`."""

    def __init__(self, sandbox: Sandbox, outputs: dict[str, Any], gateway_url: str) -> None:
        self.instance = LOCAL_INSTANCE
        self._outputs = outputs
        self._gateway_url = gateway_url
        self._lambda = sandbox.client("lambda", read_timeout=90)
        self._kinesis = sandbox.client("kinesis")
        self._s3 = sandbox.client("s3")
        self._sqs = sandbox.client("sqs")
        self._codes: dict[str, list[str]] = {}
        self.store = DynamoStore(
            sandbox.resource("dynamodb"),
            accounts_table=outputs["accounts_table"],
            sessions_table=outputs["sessions_table"],
            requests_table=outputs["requests_table"],
        )

    def _invoke_session(self, contact_id: str, channel: str, action: str) -> dict[str, str]:
        response = self._lambda.invoke(
            FunctionName=self._outputs["session_function_name"],
            Payload=json.dumps(flow_event(self.instance, contact_id, channel, action)).encode(),
        )
        payload = json.loads(response["Payload"].read())
        if response.get("FunctionError") or not isinstance(payload, dict):
            raise RuntimeError(f"the session function failed on {action}: {payload}")
        return {str(key): str(value) for key, value in payload.items()}

    def start_contact(self, contact_id: str, channel: str) -> None:
        self._invoke_session(contact_id, channel, "start")

    def summarize_contact(self, contact_id: str) -> dict[str, str]:
        return self._invoke_session(contact_id, "CHAT", "summary")

    def connect_tools(self, contact_id: str) -> MCPClient:
        return MCPClient(url=self._gateway_url, meta={CONTACT_META_KEY: contact_id})

    def emit_contact_record(self, record: dict[str, Any]) -> None:
        self._kinesis.put_record(
            StreamName=self._outputs["contact_record_stream"],
            Data=json.dumps(record, separators=(",", ":")).encode(),
            PartitionKey=record["ContactId"],
        )

    def store_transcript(self, key: str, transcript: dict[str, Any]) -> None:
        self._s3.put_object(
            Bucket=self._outputs["data_bucket"],
            Key=key,
            Body=json.dumps(transcript, separators=(",", ":")).encode(),
            ContentType="application/json",
        )

    def read_one_time_code(self, account_id: str) -> str:
        """Read the customer's text message: the queue subscribed to the one-time-code topic."""
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            response = self._sqs.receive_message(
                QueueUrl=self._outputs["handset_queue_url"], MaxNumberOfMessages=10, WaitTimeSeconds=1
            )
            for message in response.get("Messages", []):
                body = json.loads(message["Body"])
                self._codes.setdefault(body["account_id"], []).append(body["code"])
                self._sqs.delete_message(
                    QueueUrl=self._outputs["handset_queue_url"], ReceiptHandle=message["ReceiptHandle"]
                )
            if self._codes.get(account_id):
                return self._codes[account_id].pop()
        raise LookupError(f"no one-time code arrived for {account_id}")

    def account(self, account_id: str) -> Account | None:
        return self.store.get_account(account_id)

    def session(self, contact_id: str) -> Session | None:
        return self.store.get_session(contact_id)

    def requests(self, contact_id: str) -> list[ServiceRequest]:
        return self.store.list_requests(contact_id)


@contextmanager
def open_emulator_platform(sandbox: Sandbox, outputs: dict[str, Any]) -> Iterator[EmulatorPlatform]:
    """Start the local MCP gateway in front of the tool functions and yield the platform."""
    backend = LambdaBackend(sandbox.client("lambda", read_timeout=90), outputs["tool_function_names"])
    with serve_http(build_gateway(backend)) as url:
        yield EmulatorPlatform(sandbox, outputs, url)


def _now() -> int:
    return int(datetime.now(UTC).timestamp())
