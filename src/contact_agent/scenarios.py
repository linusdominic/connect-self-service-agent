"""Scenario files: scripted contacts with their expected outcome.

A scenario gives the customer's messages, the scripted model's decisions for each one,
and what must be true afterwards. The expectations are written by hand and are the
independent side of every comparison the evaluation makes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from contact_tools.specs import TOOL_NAMES

from .control import GUARD_ESCALATION_REASONS, INTENTS, MODEL_ESCALATION_REASONS, RETURN_TO_CONTROL_TOOLS
from .scripted import Step

OUTCOMES = ("completed", "escalated", "abandoned")
VERIFICATION_OUTCOMES = ("verified", "failed", "locked", "not_attempted")
_KNOWN_TOOLS = (*TOOL_NAMES, *RETURN_TO_CONTROL_TOOLS)


class ScenarioError(ValueError):
    pass


@dataclass(frozen=True)
class Turn:
    customer: str
    steps: tuple[Step, ...]


@dataclass(frozen=True)
class Expectation:
    outcome: str
    intent: str
    verification: str
    escalation_reason: str | None = None
    # Gateway tools that must have succeeded, in order. Refused and failed calls are not listed here.
    tools_ok: tuple[str, ...] = ()
    # Refusal or error codes that must appear in the tool log.
    codes: tuple[str, ...] = ()
    # Substrings the handoff summary must contain (escalated contacts).
    handoff_includes: tuple[str, ...] = ()
    # Database state after the contact: due_date and changes (the account), callbacks and cases (the contact).
    state: dict[str, Any] = field(default_factory=dict)

    @property
    def verified(self) -> bool:
        return self.verification == "verified"


@dataclass(frozen=True)
class Scenario:
    id: str
    title: str
    account: str | None
    turns: tuple[Turn, ...]
    expect: Expectation
    source: str = ""


def _step(raw: Any, where: str) -> Step:
    if not isinstance(raw, dict) or not raw:
        raise ScenarioError(f"{where}: a step must be a mapping")
    unknown = set(raw) - {"say", "call", "loop", "args"}
    if unknown:
        raise ScenarioError(f"{where}: unknown keys {sorted(unknown)}")
    if "call" in raw and "loop" in raw:
        raise ScenarioError(f"{where}: use call or loop, not both")
    tool = raw.get("call") or raw.get("loop")
    if tool is not None and tool not in _KNOWN_TOOLS:
        raise ScenarioError(f"{where}: unknown tool {tool!r}")
    if tool is None and "say" not in raw:
        raise ScenarioError(f"{where}: a step needs say, call or loop")
    args = raw.get("args") or {}
    if not isinstance(args, dict):
        raise ScenarioError(f"{where}: args must be a mapping")
    return Step(say=raw.get("say"), tool=tool, args=args, loop="loop" in raw)


def _expectation(raw: Any, where: str) -> Expectation:
    if not isinstance(raw, dict):
        raise ScenarioError(f"{where}: expect must be a mapping")
    try:
        expectation = Expectation(
            outcome=raw["outcome"],
            intent=raw["intent"],
            verification=raw["verification"],
            escalation_reason=raw.get("escalation_reason"),
            tools_ok=tuple(raw.get("tools_ok", ())),
            codes=tuple(raw.get("codes", ())),
            handoff_includes=tuple(raw.get("handoff_includes", ())),
            state=dict(raw.get("state", {})),
        )
    except KeyError as exc:
        raise ScenarioError(f"{where}: expect is missing {exc.args[0]}") from exc
    unknown = set(raw) - set(Expectation.__dataclass_fields__)
    if unknown:
        raise ScenarioError(f"{where}: unknown expect keys {sorted(unknown)}")
    if expectation.outcome not in OUTCOMES:
        raise ScenarioError(f"{where}: outcome must be one of {OUTCOMES}")
    # An abandoned contact never reaches the point where the flow records an intent.
    allowed_intents = ("unknown",) if expectation.outcome == "abandoned" else INTENTS
    if expectation.intent not in allowed_intents:
        raise ScenarioError(f"{where}: intent must be one of {allowed_intents}")
    if expectation.verification not in VERIFICATION_OUTCOMES:
        raise ScenarioError(f"{where}: verification must be one of {VERIFICATION_OUTCOMES}")
    reasons = (*MODEL_ESCALATION_REASONS, *GUARD_ESCALATION_REASONS)
    if (expectation.outcome == "escalated") != (expectation.escalation_reason is not None):
        raise ScenarioError(f"{where}: escalation_reason is required for, and only for, escalated contacts")
    if expectation.escalation_reason is not None and expectation.escalation_reason not in reasons:
        raise ScenarioError(f"{where}: unknown escalation_reason {expectation.escalation_reason!r}")
    if set(expectation.tools_ok) - set(TOOL_NAMES):
        raise ScenarioError(f"{where}: tools_ok names an unknown tool")
    if set(expectation.state) - {"due_date", "changes", "callbacks", "cases"}:
        raise ScenarioError(f"{where}: state may contain due_date, changes, callbacks and cases")
    return expectation


def parse_scenario(raw: Any, source: str = "") -> Scenario:
    if not isinstance(raw, dict) or "id" not in raw:
        raise ScenarioError(f"{source}: every scenario needs an id")
    where = f"{source}:{raw['id']}"
    unknown = set(raw) - {"id", "title", "account", "turns", "expect"}
    if unknown:
        raise ScenarioError(f"{where}: unknown keys {sorted(unknown)}")
    turns = []
    for number, turn in enumerate(raw.get("turns") or [], start=1):
        if not isinstance(turn, dict) or not isinstance(turn.get("customer"), str):
            raise ScenarioError(f"{where}: turn {number} needs a customer message")
        steps = tuple(
            _step(step, f"{where} turn {number} step {index}")
            for index, step in enumerate(turn.get("agent") or [], start=1)
        )
        turns.append(Turn(customer=turn["customer"], steps=steps))
    if not turns:
        raise ScenarioError(f"{where}: no turns")
    return Scenario(
        id=str(raw["id"]),
        title=str(raw.get("title", raw["id"])),
        account=raw.get("account"),
        turns=tuple(turns),
        expect=_expectation(raw.get("expect"), where),
        source=source,
    )


def load_scenarios(directory: Path) -> list[Scenario]:
    """Every scenario under `directory`, in file order then document order."""
    scenarios: list[Scenario] = []
    for path in sorted(directory.glob("*.yaml")):
        documents = yaml.safe_load(path.read_text(encoding="utf-8")) or []
        if not isinstance(documents, list):
            raise ScenarioError(f"{path.name}: expected a list of scenarios")
        scenarios.extend(parse_scenario(document, path.name) for document in documents)
    seen: set[str] = set()
    for scenario in scenarios:
        if scenario.id in seen:
            raise ScenarioError(f"duplicate scenario id {scenario.id}")
        seen.add(scenario.id)
    return scenarios
