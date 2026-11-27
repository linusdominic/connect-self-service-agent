"""Play scenarios and print one line per contact. Shared by the demo and the evaluation."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from dataclasses import dataclass

from .checks import check_contact
from .platform import Platform
from .scenarios import Scenario
from .simulator import ContactResult, play


@dataclass
class PlayedContact:
    scenario: Scenario
    result: ContactResult
    failures: list[str]

    @property
    def passed(self) -> bool:
        return not self.failures


def play_all(
    scenarios: Sequence[Scenario],
    platform: Platform,
    *,
    run_id: str,
    verbose: bool = True,
    model_provider: str = "scripted",
) -> list[PlayedContact]:
    played: list[PlayedContact] = []
    for index, scenario in enumerate(scenarios):
        result = play(scenario, platform, run_id=run_id, index=index, model_provider=model_provider)
        failures = check_contact(scenario, result, platform)
        played.append(PlayedContact(scenario, result, failures))
        if verbose:
            reason = f" ({result.escalation_reason})" if result.escalation_reason else ""
            print(
                f"{'PASS' if not failures else 'FAIL'}  {scenario.id:38} {result.outcome + reason:38} "
                f"turns={result.customer_turns} tools={len(result.tool_calls)}",
                flush=True,
            )
            for failure in failures:
                print(f"      - {failure}", file=sys.stderr, flush=True)
    return played


def print_transcript(result: ContactResult) -> None:
    for utterance in result.utterances:
        speaker = "customer" if utterance.role == "CUSTOMER" else "agent   "
        print(f"  {utterance.at:%H:%M:%S}  {speaker}  {utterance.text}")
    for call in result.tool_calls:
        print(f"  tool      {call.tool} -> {call.status} ({call.code})")
    if result.handoff_summary:
        print(f"  handoff   {result.handoff_summary}")
