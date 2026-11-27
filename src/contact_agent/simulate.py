"""Play the scenario set with everything in one process. No Docker, no emulator.

    uv run python -m contact_agent.simulate [--show SCENARIO_ID]

The agent loop, the MCP round trip and the tool handlers are the same code the local
stack runs; storage is in memory and nothing is written anywhere. The model comes from
AGENT_MODEL (see models.py); with a model other than the scripted one, the scenarios
supply only the customer's side.
"""

from __future__ import annotations

import argparse
import json
import logging
import uuid

from .checks import observed_summary
from .fixtures import SCENARIOS_DIR
from .models import configured_provider
from .platform import MemoryPlatform
from .run import play_all, print_transcript
from .scenarios import load_scenarios


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--show", metavar="SCENARIO_ID", help="print the transcript of one scenario")
    args = parser.parse_args()

    # One scenario makes a tool fail on purpose; its traceback is not news here.
    logging.getLogger("contact_tools.handlers").setLevel(logging.CRITICAL)
    scenarios = load_scenarios(SCENARIOS_DIR)
    platform = MemoryPlatform()
    played = play_all(
        scenarios,
        platform,
        run_id=str(uuid.uuid4()),
        verbose=args.show is None,
        model_provider=configured_provider(),
    )
    if args.show:
        for contact in played:
            if contact.scenario.id == args.show:
                print_transcript(contact.result)
                return 0
        parser.error(f"no scenario named {args.show}")
    failed = [contact for contact in played if not contact.passed]
    print(json.dumps(observed_summary([contact.result for contact in played]), indent=2))
    print(f"{len(played) - len(failed)} of {len(played)} contacts passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
