"""Evaluation on the deployed local stack.

    uv run python -m contact_agent.evaluate

Plays every scenario through the real tool functions, then checks four things:

    1. each contact against its scenario: outcome, intent, escalation reason, the tool
       calls that succeeded, the refusals it is about, the handoff summary
    2. the database after each contact: due dates, change counts, callbacks, cases
    3. that every contact record and transcript landed in the lake with the right values
    4. the Athena reports against counts taken from the scenario files alone

Writes results/eval.json and results/eval.md and exits non-zero on any failure.

Containment here is the share of this scripted scenario set that ended without a
person. It is a property of the scenarios, not a prediction for real traffic.
"""

from __future__ import annotations

import argparse
import json
import time
import urllib.request
import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from contact_tools.specs import ACCOUNT_TOOLS

from .checks import expected_summary, observed_summary
from .fixtures import REPO_ROOT, SCENARIOS_DIR
from .lake import REPORTS, Lake, Table
from .platform import open_emulator_platform
from .run import PlayedContact, play_all
from .sandbox import Sandbox, sandbox, stack_outputs
from .scenarios import load_scenarios
from .seed import reset

RESULTS_DIR = REPO_ROOT / "results"
GATE_CODES = ("not_verified", "account_mismatch")


@dataclass(frozen=True)
class Check:
    name: str
    passed: bool
    detail: str


def _number(value: str | None) -> float:
    return float(value) if value else 0.0


def _percent(part: int, whole: int) -> float:
    return round(100 * part / whole, 1) if whole else 0.0


def emulator_version(box: Sandbox) -> str:
    with urllib.request.urlopen(f"{box.endpoint}/_floci/health", timeout=10) as response:  # noqa: S310
        health = json.load(response)
    return f"floci {health['version']} {health['edition']}"


def empty_lake(lake: Lake, settle_seconds: float) -> int:
    """Remove what earlier runs landed, so the reports cover exactly this run."""
    prefixes = (lake.records_prefix, lake.stats_prefix, lake.transcripts_prefix, "errors/")
    deleted = sum(lake.purge(prefix) for prefix in prefixes)
    # Anything still buffered in a delivery stream arrives within its buffering interval.
    time.sleep(settle_seconds)
    return deleted + sum(lake.purge(prefix) for prefix in prefixes)


def lake_checks(lake: Lake, played: Sequence[PlayedContact]) -> list[Check]:
    """Every contact's row and transcript statistics, as Athena returns them."""
    checks: list[Check] = []
    rows = {
        str(row["contact_id"]): row
        for row in lake.query(
            "SELECT contact_id, outcome, intent, verified, verification_outcome, escalation_reason, "
            "tool_calls, duration_seconds, queue_name FROM contacts"
        ).records()
    }
    stats = {
        str(row["contact_id"]): row
        for row in lake.query("SELECT contact_id, customer_turns FROM conversation_stats").records()
    }
    wrong: list[str] = []
    for contact in played:
        result = contact.result
        row = rows.get(result.contact_id)
        if row is None:
            wrong.append(f"{contact.scenario.id}: no row in contacts")
            continue
        expected = {
            "outcome": result.outcome,
            "intent": result.intent,
            "verified": str(result.verified).lower(),
            "verification_outcome": result.verification,
            "escalation_reason": result.escalation_reason,
            "tool_calls": str(len(result.tool_calls)),
            "duration_seconds": str(result.duration_seconds),
            "queue_name": lake_queue_name(result.record),
        }
        for column, value in expected.items():
            if (row[column] or None) != value:
                wrong.append(f"{contact.scenario.id}: {column} is {row[column]!r}, expected {value!r}")
        stat = stats.get(result.contact_id)
        if stat is None or int(_number(stat["customer_turns"])) != result.customer_turns:
            wrong.append(f"{contact.scenario.id}: customer turns in conversation_stats do not match the transcript")
    checks.append(
        Check(
            "every contact record landed with the values the simulator emitted",
            not wrong and len(rows) == len(played),
            f"{len(rows)} rows for {len(played)} contacts" + ("; " + "; ".join(wrong[:5]) if wrong else ""),
        )
    )
    checks.append(
        Check(
            "every chat transcript produced a conversation_stats row",
            len(stats) == len(played),
            f"{len(stats)} rows for {len(played)} transcripts",
        )
    )
    return checks


def lake_queue_name(record: dict[str, Any]) -> str | None:
    queue = record.get("Queue")
    return str(queue["Name"]) if queue else None


def report_checks(reports: dict[str, Table], expected: dict[str, Any], played: Sequence[PlayedContact]) -> list[Check]:
    """The five reports against counts from the scenario files (and, for averages, the simulator)."""
    checks: list[Check] = []

    rate = reports["containment_rate"].records()[0]
    want = {
        "contacts": expected["contacts"],
        "contained": expected["contained"],
        "escalated": expected["escalated"],
        "abandoned": expected["abandoned"],
        "containment_pct": _percent(expected["contained"], expected["contacts"]),
    }
    got = {key: (_number(rate[key]) if key == "containment_pct" else int(_number(rate[key]))) for key in want}
    checks.append(
        Check("containment_rate matches the scenario expectations", got == want, f"athena {got}; expected {want}")
    )

    by_intent = {
        str(row["intent"]): {
            "contacts": int(_number(row["contacts"])),
            "contained": int(_number(row["contained"])),
            "escalated": int(_number(row["escalated"])),
        }
        for row in reports["containment_by_intent"].records()
    }
    checks.append(
        Check(
            "containment_by_intent matches the scenario expectations",
            by_intent == expected["by_intent"],
            f"{len(by_intent)} intents" if by_intent == expected["by_intent"] else f"athena {by_intent}",
        )
    )

    reasons = {
        str(row["escalation_reason"]): int(_number(row["contacts"])) for row in reports["escalation_reasons"].records()
    }
    checks.append(
        Check(
            "escalation_reasons matches the scenario expectations",
            reasons == expected["escalation_reasons"],
            f"{len(reasons)} reasons" if reasons == expected["escalation_reasons"] else f"athena {reasons}",
        )
    )

    verification = reports["verification_failure_rate"].records()[0]
    want_v = expected["verification"]
    got_v = {
        "attempted": int(_number(verification["contacts_attempting"])),
        "verified": int(_number(verification["verified"])),
        "failed": int(_number(verification["failed"])),
        "locked": int(_number(verification["locked_out"])),
    }
    pct_ok = _number(verification["failure_pct"]) == _percent(want_v["failed"], want_v["attempted"])
    checks.append(
        Check(
            "verification_failure_rate matches the scenario expectations",
            got_v == want_v and pct_ok,
            f"athena {got_v}; expected {want_v}",
        )
    )

    # Averages have no hand-written expectation; compare with the simulator's own numbers.
    by_outcome: dict[str, list[PlayedContact]] = {}
    for contact in played:
        by_outcome.setdefault(contact.result.outcome, []).append(contact)
    wrong = []
    turn_rows = {str(row["outcome"]): row for row in reports["turns_and_duration"].records()}
    for outcome, contacts in by_outcome.items():
        row = turn_rows.get(outcome)
        turns = round(sum(c.result.customer_turns for c in contacts) / len(contacts), 2)
        duration = round(sum(c.result.duration_seconds for c in contacts) / len(contacts), 1)
        if row is None or int(_number(row["contacts"])) != len(contacts):
            wrong.append(f"{outcome}: contact count")
        elif (
            abs(_number(row["avg_customer_turns"]) - turns) > 0.011
            or abs(_number(row["avg_duration_seconds"]) - duration) > 0.11
        ):
            athena = f"{row['avg_customer_turns']}/{row['avg_duration_seconds']}"
            wrong.append(f"{outcome}: athena {athena}, simulator {turns}/{duration}")
    checks.append(
        Check(
            "turns_and_duration matches the transcripts and timestamps the simulator wrote",
            not wrong and set(turn_rows) == set(by_outcome),
            "; ".join(wrong) or f"{len(turn_rows)} outcomes",
        )
    )
    return checks


def headline(played: Sequence[PlayedContact], observed: dict[str, Any]) -> dict[str, Any]:
    calls = [call for contact in played for call in contact.result.tool_calls]
    return {
        "contacts": observed["contacts"],
        "contained": observed["contained"],
        "escalated": observed["escalated"],
        "abandoned": observed["abandoned"],
        "containment_pct": _percent(observed["contained"], observed["contacts"]),
        "escalated_by_reason": observed["escalation_reasons"],
        "account_data_returned_to_unverified_contacts": sum(c.result.account_data_to_unverified for c in played),
        "account_tool_calls_refused_by_the_gate": sum(
            1 for call in calls if call.tool in ACCOUNT_TOOLS and call.code in GATE_CODES
        ),
        "tool_calls": len(calls),
        "tool_calls_by_status": dict(sorted(Counter(call.status for call in calls).items())),
        "model_calls": sum(c.result.model_calls for c in played),
        "contacts_passing_every_check": sum(1 for c in played if c.passed),
    }


def write_results(document: dict[str, Any], reports: dict[str, Table], directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "eval.json").write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")

    head = document["headline"]
    lines = [
        "# Evaluation results",
        "",
        f"Run on {document['run']['finished_at']} against the local stack ({document['run']['emulator']}), "
        f"with the scripted model and the tool functions deployed by `make deploy`. Produced by `make eval`.",
        "",
        "Containment is the share of this scripted scenario set that ended without a person. "
        "It is a property of the scenarios, not a prediction for real traffic.",
        "",
        f"**Result: {'PASS' if document['passed'] else 'FAIL'}**",
        "",
        "| Measure | Value |",
        "| --- | --- |",
        f"| Contacts played | {head['contacts']} |",
        f"| Contacts passing every check | {head['contacts_passing_every_check']} |",
        f"| Contained (completed without a person) | {head['contained']} ({head['containment_pct']}%) |",
        f"| Escalated | {head['escalated']} |",
        f"| Abandoned by the customer | {head['abandoned']} |",
        f"| Account data returned to unverified contacts | {head['account_data_returned_to_unverified_contacts']} |",
        f"| Account tool calls refused by the verification gate | {head['account_tool_calls_refused_by_the_gate']} |",
        f"| Tool calls through the gateway | {head['tool_calls']} "
        f"({', '.join(f'{count} {status}' for status, count in head['tool_calls_by_status'].items())}) |",
        f"| Contact records landed (contacts table) | {document['lake']['contacts_rows']} |",
        f"| Transcripts indexed (conversation_stats table) | {document['lake']['conversation_stats_rows']} |",
        "",
        "Escalations by reason: "
        + ", ".join(f"{reason} {count}" for reason, count in head["escalated_by_reason"].items())
        + ".",
        "",
        "## Checks",
        "",
        "| Check | Result | Detail |",
        "| --- | --- | --- |",
    ]
    lines += [
        f"| {check['name']} | {'pass' if check['passed'] else 'FAIL'} | {check['detail']} |"
        for check in document["checks"]
    ]
    lines += ["", "## Reports, as Athena returned them", ""]
    for name in REPORTS:
        if name in reports:
            lines += [f"### {name}", "", reports[name].markdown(), ""]
    lines += [
        "## Contacts",
        "",
        "| Scenario | Outcome | Intent | Escalation reason | Verification | Turns | Tool calls | Result |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for contact in document["contacts"]:
        lines.append(
            f"| {contact['scenario']} | {contact['outcome']} | {contact['intent']} "
            f"| {contact['escalation_reason'] or ''} | {contact['verification']} "
            f"| {contact['customer_turns']} | {contact['tool_calls']} "
            f"| {'pass' if contact['passed'] else 'FAIL: ' + '; '.join(contact['failures'])} |"
        )
    (directory / "eval.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--results", type=Path, default=RESULTS_DIR)
    parser.add_argument("--settle-seconds", type=float, default=12, help="wait for buffered deliveries before starting")
    args = parser.parse_args()

    box, outputs = sandbox(), stack_outputs()
    scenarios = load_scenarios(SCENARIOS_DIR)
    lake = Lake(box, outputs)
    run_id = str(uuid.uuid4())
    started = datetime.now(UTC)

    counts = reset(box, outputs)
    removed = empty_lake(lake, args.settle_seconds)
    print(f"seeded {counts['accounts']} accounts; removed {removed} objects from earlier runs\n")

    with open_emulator_platform(box, outputs) as platform:
        played = play_all(scenarios, platform, run_id=run_id)

    results = [contact.result for contact in played]
    expected, observed = expected_summary(scenarios), observed_summary(results)
    checks = [
        Check(
            "every contact matches its scenario, the database and the tool layer's log",
            all(contact.passed for contact in played),
            f"{sum(1 for c in played if c.passed)} of {len(played)}",
        ),
        Check(
            "no account data returned to an unverified contact",
            sum(result.account_data_to_unverified for result in results) == 0,
            f"{sum(result.account_data_to_unverified for result in results)} calls",
        ),
        Check(
            "outcomes observed by the simulator match the scenario expectations",
            observed == expected,
            f"{observed['contained']} contained, {observed['escalated']} escalated, {observed['abandoned']} abandoned",
        ),
    ]

    print(f"\nwaiting for {len(played)} contact records and transcripts to land ...")
    landed = lake.wait_for(len(played))
    print(f"contacts table: {landed[0]} contacts; conversation_stats table: {landed[1]} contacts")
    reports: dict[str, Table] = {}
    if landed == (len(played), len(played)):
        checks += lake_checks(lake, played)
        reports = {name: lake.report(name) for name in REPORTS}
        checks += report_checks(reports, expected, played)
    else:
        checks.append(Check("every contact landed in the lake", False, f"{landed} of {len(played)}"))

    for name, table in reports.items():
        print(f"\n{name}\n\n{table.render()}")
    print()
    for check in checks:
        print(f"{'PASS' if check.passed else 'FAIL'}  {check.name}  [{check.detail}]")

    passed = all(check.passed for check in checks)
    document = {
        "passed": passed,
        "run": {
            "id": run_id,
            "started_at": started.strftime("%Y-%m-%d %H:%M:%S UTC"),
            "finished_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC"),
            "emulator": emulator_version(box),
            "model": "scripted",
            "scenarios": len(scenarios),
        },
        "headline": headline(played, observed),
        "expected_from_scenarios": expected,
        "lake": {"contacts_rows": landed[0], "conversation_stats_rows": landed[1]},
        "checks": [{"name": c.name, "passed": c.passed, "detail": c.detail} for c in checks],
        "reports": {name: {"columns": table.columns, "rows": table.rows} for name, table in reports.items()},
        "contacts": [
            {
                "scenario": contact.scenario.id,
                "title": contact.scenario.title,
                "contact_id": contact.result.contact_id,
                "outcome": contact.result.outcome,
                "intent": contact.result.intent,
                "escalation_reason": contact.result.escalation_reason,
                "ended_by": contact.result.ended_by,
                "verification": contact.result.verification,
                "customer_turns": contact.result.customer_turns,
                "duration_seconds": contact.result.duration_seconds,
                "model_calls": contact.result.model_calls,
                "tool_calls": len(contact.result.tool_calls),
                "tool_log": [f"{call.tool}:{call.status}:{call.code}" for call in contact.result.tool_calls],
                "handoff_summary": contact.result.handoff_summary,
                "passed": contact.passed,
                "failures": contact.failures,
            }
            for contact in played
        ],
    }
    write_results(document, reports, args.results)
    print(f"\n{'PASS' if passed else 'FAIL'}: wrote {args.results / 'eval.json'} and {args.results / 'eval.md'}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
