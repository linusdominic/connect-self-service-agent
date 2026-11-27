"""The analytics side: named Athena queries over the landed contact records.

The SQL lives in src/contact_agent/sql/, one file per report, and is written to mean
the same thing in Athena's engine and in the emulator's (no engine-specific functions).
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from importlib import resources
from typing import Any

from .sandbox import Sandbox

REPORTS = (
    "containment_rate",
    "containment_by_intent",
    "escalation_reasons",
    "turns_and_duration",
    "verification_failure_rate",
)


class LakeError(RuntimeError):
    pass


def report_sql(name: str) -> str:
    return resources.files("contact_agent").joinpath(f"sql/{name}.sql").read_text(encoding="utf-8")


@dataclass(frozen=True)
class Table:
    columns: tuple[str, ...]
    rows: tuple[tuple[str | None, ...], ...]

    def records(self) -> list[dict[str, str | None]]:
        return [dict(zip(self.columns, row, strict=True)) for row in self.rows]

    def render(self) -> str:
        cells = [list(self.columns), *[["" if value is None else value for value in row] for row in self.rows]]
        widths = [max(len(row[i]) for row in cells) for i in range(len(self.columns))]
        lines = [
            "  ".join(value.ljust(width) for value, width in zip(row, widths, strict=True)).rstrip() for row in cells
        ]
        lines.insert(1, "  ".join("-" * width for width in widths))
        return "\n".join(lines)

    def markdown(self) -> str:
        lines = ["| " + " | ".join(self.columns) + " |", "|" + "|".join(" --- " for _ in self.columns) + "|"]
        lines += ["| " + " | ".join("" if value is None else value for value in row) + " |" for row in self.rows]
        return "\n".join(lines)


class Lake:
    def __init__(self, sandbox: Sandbox, outputs: dict[str, Any]) -> None:
        self._athena = sandbox.client("athena")
        self._s3 = sandbox.client("s3")
        self._bucket: str = outputs["data_bucket"]
        self._database: str = outputs["glue_database"]
        self._workgroup: str = outputs["athena_workgroup"]
        self.records_prefix: str = outputs["records_prefix"]
        self.stats_prefix: str = outputs["stats_prefix"]
        self.transcripts_prefix: str = outputs["transcripts_prefix"]

    def object_count(self, prefix: str) -> int:
        count = 0
        for page in self._s3.get_paginator("list_objects_v2").paginate(Bucket=self._bucket, Prefix=prefix):
            count += len(page.get("Contents", []))
        return count

    def purge(self, prefix: str) -> int:
        """Delete every object (and, the bucket being versioned, every version) under a prefix."""
        deleted = 0
        for page in self._s3.get_paginator("list_object_versions").paginate(Bucket=self._bucket, Prefix=prefix):
            for entry in [*page.get("Versions", []), *page.get("DeleteMarkers", [])]:
                self._s3.delete_object(Bucket=self._bucket, Key=entry["Key"], VersionId=entry["VersionId"])
                deleted += 1
        return deleted

    def has_data(self) -> bool:
        """Both tables have at least one object. Checked before any SQL is run."""
        return self.object_count(self.records_prefix) > 0 and self.object_count(self.stats_prefix) > 0

    def query(self, sql: str, *, timeout: float = 60) -> Table:
        execution = self._athena.start_query_execution(
            QueryString=sql,
            QueryExecutionContext={"Database": self._database},
            WorkGroup=self._workgroup,
        )["QueryExecutionId"]
        deadline = time.monotonic() + timeout
        while True:
            status = self._athena.get_query_execution(QueryExecutionId=execution)["QueryExecution"]["Status"]
            if status["State"] == "SUCCEEDED":
                break
            if status["State"] in ("FAILED", "CANCELLED"):
                raise LakeError(f"query {status['State']}: {status.get('StateChangeReason', 'no reason given')}")
            if time.monotonic() > deadline:
                raise LakeError("query timed out")
            time.sleep(0.2)
        rows: list[tuple[str | None, ...]] = []
        for page in self._athena.get_paginator("get_query_results").paginate(QueryExecutionId=execution):
            rows.extend(tuple(cell.get("VarCharValue") for cell in row["Data"]) for row in page["ResultSet"]["Rows"])
        if not rows:
            raise LakeError("query returned no header row")
        header = tuple(str(name) for name in rows[0])
        return Table(columns=header, rows=tuple(rows[1:]))

    def report(self, name: str) -> Table:
        return self.query(report_sql(name))

    def landed(self) -> tuple[int, int]:
        """Distinct contacts in each table: (contacts, conversation_stats)."""
        contacts = self.query("SELECT COUNT(DISTINCT contact_id) AS n FROM contacts").rows[0][0]
        stats = self.query("SELECT COUNT(DISTINCT contact_id) AS n FROM conversation_stats").rows[0][0]
        return int(contacts or 0), int(stats or 0)

    def wait_for(self, contacts: int, *, timeout: float = 120) -> tuple[int, int]:
        """Wait until both tables hold `contacts` distinct contacts. Returns the final counts."""
        deadline = time.monotonic() + timeout
        seen = (0, 0)
        while time.monotonic() < deadline:
            if self.has_data():
                seen = self.landed()
                if seen[0] >= contacts and seen[1] >= contacts:
                    return seen
            time.sleep(2)
        return seen
