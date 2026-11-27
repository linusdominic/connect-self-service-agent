"""Contact records and chat transcripts in the shape Amazon Connect writes them.

The simulator stands in for Connect's channel, so it has to produce what Connect would
have produced for the same contact: one contact record (the fields below are the subset
of Connect's contact record data model that this project's pipeline reads or passes
through) and one transcript object per chat contact. Nothing downstream can tell the
difference, which is what lets the pipeline and the reports run unchanged on AWS.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_URL, uuid5

CONTACT_RECORD_FORMAT_VERSION = "2017-03-10"
TRANSCRIPT_VERSION = "2019-08-26"

# Field name -> allowed types. The schema test and the evaluation both check against this.
CONTACT_RECORD_FIELDS: dict[str, tuple[type, ...]] = {
    "AWSAccountId": (str,),
    "AWSContactTraceRecordFormatVersion": (str,),
    "Agent": (type(None),),
    "AgentConnectionAttempts": (int,),
    "Attributes": (dict,),
    "Channel": (str,),
    "ConnectedToSystemTimestamp": (str,),
    "ContactId": (str,),
    "CustomerEndpoint": (type(None),),
    "DisconnectReason": (str,),
    "DisconnectTimestamp": (str,),
    "InitialContactId": (type(None),),
    "InitiationMethod": (str,),
    "InitiationTimestamp": (str,),
    "InstanceARN": (str,),
    "LastUpdateTimestamp": (str,),
    "NextContactId": (type(None),),
    "PreviousContactId": (type(None),),
    "Queue": (dict, type(None)),
    "SystemEndpoint": (type(None),),
}
QUEUE_FIELDS = ("ARN", "Name", "EnqueueTimestamp", "DequeueTimestamp", "Duration")
INITIATION_METHODS = {"CHAT": "API", "VOICE": "INBOUND"}


def timestamp(moment: datetime) -> str:
    """UTC, second precision, Z suffix: 2026-11-02T14:00:05Z."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class ConnectInstance:
    """Identifiers a contact record carries about where it came from."""

    account_id: str
    region: str
    instance_id: str
    instance_alias: str
    queue_id: str
    queue_name: str

    @property
    def arn(self) -> str:
        return f"arn:aws:connect:{self.region}:{self.account_id}:instance/{self.instance_id}"

    @property
    def queue_arn(self) -> str:
        return f"{self.arn}/queue/{self.queue_id}"


def build_contact_record(
    *,
    instance: ConnectInstance,
    contact_id: str,
    channel: str,
    initiated_at: datetime,
    disconnected_at: datetime,
    disconnect_reason: str,
    attributes: Mapping[str, str],
    enqueued_at: datetime | None,
) -> dict[str, Any]:
    """One contact record. `enqueued_at` is set when the flow transferred the contact to the queue."""
    queue: dict[str, Any] | None = None
    if enqueued_at is not None:
        queue = {
            "ARN": instance.queue_arn,
            "Name": instance.queue_name,
            "EnqueueTimestamp": timestamp(enqueued_at),
            "DequeueTimestamp": None,
            "Duration": int((disconnected_at - enqueued_at).total_seconds()),
        }
    return {
        "AWSAccountId": instance.account_id,
        "AWSContactTraceRecordFormatVersion": CONTACT_RECORD_FORMAT_VERSION,
        "Agent": None,
        "AgentConnectionAttempts": 0,
        "Attributes": {str(key): str(value) for key, value in attributes.items()},
        "Channel": channel,
        "ConnectedToSystemTimestamp": timestamp(initiated_at),
        "ContactId": contact_id,
        "CustomerEndpoint": None,
        "DisconnectReason": disconnect_reason,
        "DisconnectTimestamp": timestamp(disconnected_at),
        "InitialContactId": None,
        "InitiationMethod": INITIATION_METHODS[channel],
        "InitiationTimestamp": timestamp(initiated_at),
        "InstanceARN": instance.arn,
        "LastUpdateTimestamp": timestamp(disconnected_at),
        "NextContactId": None,
        "PreviousContactId": None,
        "Queue": queue,
        "SystemEndpoint": None,
    }


def validate_contact_record(record: Mapping[str, Any]) -> list[str]:
    """Problems with a contact record, empty when it has the expected shape."""
    problems = [f"missing field {name}" for name in CONTACT_RECORD_FIELDS if name not in record]
    problems += [f"unexpected field {name}" for name in record if name not in CONTACT_RECORD_FIELDS]
    for name, allowed in CONTACT_RECORD_FIELDS.items():
        if name in record and not isinstance(record[name], allowed):
            problems.append(f"{name} has type {type(record[name]).__name__}")
    if problems:
        return problems
    for name in ("InitiationTimestamp", "ConnectedToSystemTimestamp", "DisconnectTimestamp", "LastUpdateTimestamp"):
        try:
            datetime.strptime(record[name], "%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            problems.append(f"{name} is not an ISO 8601 UTC timestamp")
    if record["Channel"] not in INITIATION_METHODS:
        problems.append(f"Channel {record['Channel']!r} is not CHAT or VOICE")
    if any(not isinstance(k, str) or not isinstance(v, str) for k, v in record["Attributes"].items()):
        problems.append("Attributes must map strings to strings")
    if record["Queue"] is not None and tuple(record["Queue"]) != QUEUE_FIELDS:
        problems.append("Queue does not have the expected fields")
    if not problems and record["DisconnectTimestamp"] < record["InitiationTimestamp"]:
        problems.append("the contact disconnects before it starts")
    return problems


@dataclass(frozen=True)
class Utterance:
    role: str  # CUSTOMER or SYSTEM
    text: str
    at: datetime


def transcript_key(instance: ConnectInstance, contact_id: str, initiated_at: datetime) -> str:
    """Where the transcript object goes: a dated prefix, one object per contact."""
    stamp = initiated_at.astimezone(UTC)
    return (
        f"connect/{instance.instance_alias}/ChatTranscripts/{stamp:%Y/%m/%d}/{contact_id}_{stamp:%Y%m%dT%H%M}_UTC.json"
    )


def build_transcript(*, instance: ConnectInstance, contact_id: str, utterances: Sequence[Utterance]) -> dict[str, Any]:
    participants = {
        "CUSTOMER": str(uuid5(NAMESPACE_URL, f"{contact_id}/customer")),
        "SYSTEM": str(uuid5(NAMESPACE_URL, f"{contact_id}/system")),
    }
    names = {"CUSTOMER": "Customer", "SYSTEM": "Larkfield Assistant"}
    return {
        "Version": TRANSCRIPT_VERSION,
        "AWSAccountId": instance.account_id,
        "InstanceId": instance.instance_id,
        "InitialContactId": contact_id,
        "ContactId": contact_id,
        "Participants": [{"ParticipantId": participant} for participant in participants.values()],
        "Transcript": [
            {
                "AbsoluteTime": utterance.at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                "Content": utterance.text,
                "ContentType": "text/plain",
                "Id": str(uuid5(NAMESPACE_URL, f"{contact_id}/message/{index}")),
                "Type": "MESSAGE",
                "ParticipantId": participants[utterance.role],
                "DisplayName": names[utterance.role],
                "ParticipantRole": utterance.role,
            }
            for index, utterance in enumerate(utterances)
        ],
    }
