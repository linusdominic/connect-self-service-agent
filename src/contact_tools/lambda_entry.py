"""Lambda entry points. Configuration comes from environment variables set by Terraform.

tool_handler          one function per tool; TOOL_NAME fixes which tool it runs
session_handler       invoked by the contact flow (start, summary)
transform_handler     Firehose data transformation: contact record -> flat row
transcript_handler    S3 notification for a chat transcript -> statistics row
"""

from __future__ import annotations

import base64
import json
import logging
import os
import urllib.parse
from datetime import UTC, date, datetime
from functools import cache
from typing import Any

import boto3

from .dynamo import DynamoStore
from .handlers import Deps, Result, run_tool
from .pipeline import flatten_contact_record, transcript_stats
from .session import handle_flow_event

logging.getLogger().setLevel(logging.INFO)
logger = logging.getLogger(__name__)


class SnsNotifier:
    """Publishes one-time codes to the topic the lender's SMS sender subscribes to."""

    def __init__(self, topic_arn: str) -> None:
        self._topic_arn = topic_arn
        self._sns = boto3.client("sns")

    def send_one_time_code(self, account_id: str, phone_last4: str, code: str) -> None:
        self._sns.publish(
            TopicArn=self._topic_arn,
            Message=json.dumps({"account_id": account_id, "phone_last4": phone_last4, "code": code}),
        )


class _NoNotifier:
    def send_one_time_code(self, account_id: str, phone_last4: str, code: str) -> None:
        raise RuntimeError("this function is not configured to send one-time codes")


@cache
def _store() -> DynamoStore:
    return DynamoStore(
        boto3.resource("dynamodb"),
        accounts_table=os.environ["ACCOUNTS_TABLE"],
        sessions_table=os.environ["SESSIONS_TABLE"],
        requests_table=os.environ["REQUESTS_TABLE"],
    )


@cache
def _pepper() -> bytes:
    secret = boto3.client("secretsmanager").get_secret_value(SecretId=os.environ["KBA_PEPPER_SECRET_ARN"])
    return str(secret["SecretString"]).encode()


def _business_date() -> date:
    pinned = os.environ.get("BUSINESS_DATE")
    return date.fromisoformat(pinned) if pinned else datetime.now(UTC).date()


@cache
def _deps() -> Deps:
    topic = os.environ.get("ONE_TIME_CODE_TOPIC_ARN")
    return Deps(
        store=_store(),
        notifier=SnsNotifier(topic) if topic else _NoNotifier(),
        pepper=_pepper,
        business_date=_business_date,
    )


def tool_handler(event: dict[str, Any], context: object) -> Result:
    return run_tool(_deps(), os.environ["TOOL_NAME"], event)


def session_handler(event: dict[str, Any], context: object) -> dict[str, str]:
    return handle_flow_event(_store(), event, int(datetime.now(UTC).timestamp()))


def transform_handler(event: dict[str, Any], context: object) -> dict[str, Any]:
    output = []
    for record in event["records"]:
        try:
            row = flatten_contact_record(json.loads(base64.b64decode(record["data"])))
        except (KeyError, ValueError, TypeError):
            logger.exception("contact record %s could not be flattened", record["recordId"])
            output.append({"recordId": record["recordId"], "result": "ProcessingFailed", "data": record["data"]})
            continue
        line = json.dumps(row, separators=(",", ":")) + "\n"
        output.append(
            {"recordId": record["recordId"], "result": "Ok", "data": base64.b64encode(line.encode()).decode()}
        )
    return {"records": output}


def transcript_handler(event: dict[str, Any], context: object) -> dict[str, int]:
    s3 = boto3.client("s3")
    firehose = boto3.client("firehose")
    written = 0
    for record in event.get("Records", []):
        bucket = record["s3"]["bucket"]["name"]
        key = urllib.parse.unquote_plus(record["s3"]["object"]["key"])
        transcript = json.loads(s3.get_object(Bucket=bucket, Key=key)["Body"].read())
        row = transcript_stats(transcript, object_key=key)
        firehose.put_record(
            DeliveryStreamName=os.environ["STATS_DELIVERY_STREAM"],
            Record={"Data": (json.dumps(row, separators=(",", ":")) + "\n").encode()},
        )
        written += 1
    return {"written": written}
