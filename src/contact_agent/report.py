"""Print the containment and escalation report from Athena.

uv run python -m contact_agent.report [NAME ...]
"""

from __future__ import annotations

import argparse

from .lake import REPORTS, Lake
from .sandbox import sandbox, stack_outputs


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("names", nargs="*", choices=[*REPORTS, []], help="reports to print (default: all)")
    args = parser.parse_args()

    lake = Lake(sandbox(), stack_outputs())
    if not lake.has_data():
        print("No contact records have landed yet. Run `make e2e` or `make eval` first.")
        return 1
    for name in args.names or REPORTS:
        print(f"\n{name}\n")
        print(lake.report(name).render())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
