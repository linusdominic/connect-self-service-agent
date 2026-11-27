"""Put the local stack into its starting state.

    uv run python -m contact_agent.seed

Writes the verification pepper if the secret has no value yet, writes every fixture
account (with the keyed digest of its verification answers, never the answers), and
deletes all sessions and service requests. Run by `make deploy` and at the start of
`make eval`, so every evaluation starts from the same accounts.
"""

from __future__ import annotations

import secrets
from typing import Any

from botocore.exceptions import ClientError

from contact_tools.dynamo import DynamoStore

from .fixtures import load_account_fixtures
from .sandbox import Sandbox, sandbox, stack_outputs


def ensure_pepper(box: Sandbox, secret_arn: str) -> bytes:
    client = box.client("secretsmanager")
    try:
        return str(client.get_secret_value(SecretId=secret_arn)["SecretString"]).encode()
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "ResourceNotFoundException":
            raise
    value = secrets.token_hex(32)
    client.put_secret_value(SecretId=secret_arn, SecretString=value)
    return value.encode()


def _clear(table: Any, keys: tuple[str, ...]) -> int:
    deleted = 0
    scan: dict[str, Any] = {"ProjectionExpression": ", ".join(keys), "ConsistentRead": True}
    while True:
        page = table.scan(**scan)
        with table.batch_writer() as batch:
            for item in page.get("Items", []):
                batch.delete_item(Key={key: item[key] for key in keys})
                deleted += 1
        if "LastEvaluatedKey" not in page:
            return deleted
        scan["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def reset(box: Sandbox, outputs: dict[str, Any]) -> dict[str, int]:
    pepper = ensure_pepper(box, outputs["kba_pepper_secret_arn"])
    dynamodb = box.resource("dynamodb")
    store = DynamoStore(
        dynamodb,
        accounts_table=outputs["accounts_table"],
        sessions_table=outputs["sessions_table"],
        requests_table=outputs["requests_table"],
    )
    fixtures = load_account_fixtures()
    for fixture in fixtures:
        store.put_account(fixture.to_account(pepper))
    return {
        "accounts": len(fixtures),
        "sessions_deleted": _clear(dynamodb.Table(outputs["sessions_table"]), ("contact_id",)),
        "requests_deleted": _clear(dynamodb.Table(outputs["requests_table"]), ("contact_id", "request_key")),
    }


def main() -> int:
    counts = reset(sandbox(), stack_outputs())
    print(
        f"seeded {counts['accounts']} accounts; cleared {counts['sessions_deleted']} sessions "
        f"and {counts['requests_deleted']} service requests"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
