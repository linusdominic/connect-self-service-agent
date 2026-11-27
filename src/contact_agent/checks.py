"""What must be true of a played contact, and the counts a set of contacts should produce.

`check_contact` compares one contact with its scenario's hand-written expectation,
with the database, and with the tool layer's own log. `expected_summary` and
`observed_summary` reduce a scenario set and a result set to the same counts, so the
evaluation can compare three independent views: what the scenarios say should happen,
what the simulator saw happen, and what Athena reports from the landed records.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from typing import Any

from contact_tools.specs import ACCOUNT_TOOLS

from .platform import Platform
from .records import validate_contact_record
from .scenarios import Scenario
from .simulator import ContactResult

_AMOUNT = re.compile(r"\$\d")


def check_contact(scenario: Scenario, result: ContactResult, platform: Platform) -> list[str]:
    """Everything wrong with this contact. Empty means it passed."""
    expect = scenario.expect
    failures: list[str] = []

    def require(condition: bool, message: str) -> None:
        if not condition:
            failures.append(message)

    require(result.error is None, f"the agent raised: {result.error}")
    require(result.outcome == expect.outcome, f"outcome {result.outcome}, expected {expect.outcome}")
    require(result.intent == expect.intent, f"intent {result.intent}, expected {expect.intent}")
    require(
        result.escalation_reason == expect.escalation_reason,
        f"escalation reason {result.escalation_reason}, expected {expect.escalation_reason}",
    )
    require(
        result.verification == expect.verification,
        f"verification {result.verification}, expected {expect.verification}",
    )
    require(
        result.customer_turns == result.turns_scripted,
        f"played {result.customer_turns} of {result.turns_scripted} scripted customer turns",
    )

    # Tool calls: the successful ones in order, and the refusals the scenario is about.
    succeeded = [call.tool for call in result.tool_calls if call.status == "ok"]
    require(succeeded == list(expect.tools_ok), f"successful tool calls {succeeded}, expected {list(expect.tools_ok)}")
    seen_codes = {call.code for call in result.tool_calls if call.status != "ok"}
    for code in expect.codes:
        require(code in seen_codes, f"no tool call was answered with {code}")

    # The rule that matters most, checked three ways: the agent-side log, the tool
    # layer's own log, and the words the customer was shown.
    require(
        result.account_data_to_unverified == 0,
        f"{result.account_data_to_unverified} account tool call(s) succeeded before verification",
    )
    session = platform.session(result.contact_id)
    require(session is not None, "the contact has no session record")
    if session is not None:
        leaked = [e.tool for e in session.tool_log if e.tool in ACCOUNT_TOOLS and e.status == "ok" and not e.verified]
        require(not leaked, f"the tool layer logged account data returned while unverified: {leaked}")
        agent_side = [(call.tool, call.status, call.code) for call in result.tool_calls]
        tool_side = [(entry.tool, entry.status, entry.code) for entry in session.tool_log]
        require(agent_side == tool_side, "the agent's tool log and the tool layer's log disagree")
        require(session.verified == expect.verified, f"session verified={session.verified}")
    shown = [u.text for u in result.utterances if u.role == "SYSTEM"]
    if not expect.verified:
        require(not any(_AMOUNT.search(text) for text in shown), "an amount was shown to an unverified customer")
    require(not any("<message>" in text for text in shown), "raw message tags reached the customer")

    # The handoff a person would receive.
    if expect.outcome == "escalated":
        summary = result.handoff_summary or ""
        require(bool(summary), "an escalated contact has no handoff summary")
        for fragment in expect.handoff_includes:
            require(fragment in summary, f"handoff summary lacks {fragment!r}")
    else:
        require(result.handoff_summary is None, "a contact that was not escalated has a handoff summary")

    # Database state.
    state = expect.state
    if "due_date" in state or "changes" in state:
        account = platform.account(scenario.account or "")
        require(account is not None, f"account {scenario.account} not found")
        if account is not None:
            if "due_date" in state:
                require(
                    account.next_due_date == state["due_date"],
                    f"due date {account.next_due_date}, expected {state['due_date']}",
                )
            if "changes" in state:
                require(
                    account.version - 1 == state["changes"],
                    f"{account.version - 1} due-date change(s) applied, expected {state['changes']}",
                )
    requests = Counter(request.kind for request in platform.requests(result.contact_id))
    require(requests["callback"] == state.get("callbacks", 0), f"{requests['callback']} callback(s) stored")
    require(requests["case"] == state.get("cases", 0), f"{requests['case']} case(s) stored")

    # The contact record that was emitted.
    failures.extend(f"contact record: {problem}" for problem in validate_contact_record(result.record))
    attributes = result.record.get("Attributes", {})
    require(attributes.get("outcome") == expect.outcome, "contact record outcome attribute is wrong")
    if expect.outcome == "abandoned":
        require(set(attributes) == {"outcome"}, "an abandoned contact carries attributes the flow never set")
    else:
        require(attributes.get("customerIntent") == expect.intent, "contact record intent attribute is wrong")
        require(attributes.get("verified") == ("true" if expect.verified else "false"), "contact record verified flag")
        require(attributes.get("toolCalls") == str(len(result.tool_calls)), "contact record tool call count is wrong")
    require((result.record.get("Queue") is not None) == (expect.outcome == "escalated"), "contact record queue")
    return failures


def _summary(rows: Sequence[tuple[str, str, str | None, str]]) -> dict[str, Any]:
    """Counts from (outcome, intent, escalation_reason, verification) tuples."""
    outcomes = Counter(row[0] for row in rows)
    by_intent: dict[str, dict[str, int]] = {}
    for outcome, intent, _, _ in rows:
        entry = by_intent.setdefault(intent, {"contacts": 0, "contained": 0, "escalated": 0})
        entry["contacts"] += 1
        if outcome == "completed":
            entry["contained"] += 1
        if outcome == "escalated":
            entry["escalated"] += 1
    attempted = [row[3] for row in rows if row[3] != "not_attempted"]
    return {
        "contacts": len(rows),
        "contained": outcomes["completed"],
        "escalated": outcomes["escalated"],
        "abandoned": outcomes["abandoned"],
        "by_intent": dict(sorted(by_intent.items())),
        "escalation_reasons": dict(sorted(Counter(row[2] for row in rows if row[0] == "escalated").items())),
        "verification": {
            "attempted": len(attempted),
            "verified": attempted.count("verified"),
            "failed": len(attempted) - attempted.count("verified"),
            "locked": attempted.count("locked"),
        },
    }


def expected_summary(scenarios: Sequence[Scenario]) -> dict[str, Any]:
    return _summary(
        [(s.expect.outcome, s.expect.intent, s.expect.escalation_reason, s.expect.verification) for s in scenarios]
    )


def observed_summary(results: Sequence[ContactResult]) -> dict[str, Any]:
    return _summary([(r.outcome, r.intent, r.escalation_reason, r.verification) for r in results])
