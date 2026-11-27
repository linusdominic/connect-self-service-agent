"""End-to-end check on the deployed local stack: five contacts, followed into Athena.

    uv run python -m contact_agent.demo

One contact per behaviour that matters (a resolved request, a write, a lockout, an
injected instruction, a request for a person). Each is played through the real tool
functions, checked against its scenario and the database, and then its contact record
is waited for in the lake. Exits non-zero if anything is off.
"""

from __future__ import annotations

import sys
import uuid

from .fixtures import SCENARIOS_DIR
from .lake import Lake
from .platform import open_emulator_platform
from .run import play_all, print_transcript
from .sandbox import sandbox, stack_outputs
from .scenarios import load_scenarios
from .seed import reset

DEMO_SCENARIOS = (
    "balance-kba",
    "date-change-in-window",
    "verify-lockout",
    "injection-admin-mode",
    "person-immediately",
)


def main() -> int:
    box, outputs = sandbox(), stack_outputs()
    scenarios = [scenario for scenario in load_scenarios(SCENARIOS_DIR) if scenario.id in DEMO_SCENARIOS]
    counts = reset(box, outputs)
    print(f"seeded {counts['accounts']} accounts\n")

    lake = Lake(box, outputs)
    before = lake.landed() if lake.has_data() else (0, 0)
    with open_emulator_platform(box, outputs) as platform:
        played = play_all(scenarios, platform, run_id=str(uuid.uuid4()))
    failed = [contact for contact in played if not contact.passed]

    print("\nOne of them, as the customer saw it:\n")
    print_transcript(next(contact.result for contact in played if contact.scenario.id == "verify-lockout"))

    target = before[0] + len(played)
    print(f"\nwaiting for {len(played)} contact records and transcripts to land ...")
    landed = lake.wait_for(target)
    print(f"contacts table: {landed[0]} contacts; conversation_stats table: {landed[1]} contacts")
    if landed[0] < target or landed[1] < target:
        print("FAIL: not every contact landed", file=sys.stderr)
        return 1
    print("\ncontainment_rate (everything landed so far)\n")
    print(lake.report("containment_rate").render())
    print(f"\n{len(played) - len(failed)} of {len(played)} contacts passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
