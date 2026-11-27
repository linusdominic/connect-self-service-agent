"""Serve the tool contract over MCP on loopback, backed by the deployed tool functions.

    uv run python -m contact_agent.gateway [--port 45691]

This is the local stand-in for the AgentCore Gateway endpoint: any MCP client can list
and call the six tools. A call must carry the contact id as request metadata under
"connect.contactId", and that contact must have a session.
"""

from __future__ import annotations

import argparse
import threading

from ..sandbox import sandbox, stack_outputs
from .backends import LambdaBackend
from .server import CONTACT_META_KEY, build_gateway, serve_http


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=45691)
    args = parser.parse_args()

    box, outputs = sandbox(), stack_outputs()
    backend = LambdaBackend(box.client("lambda", read_timeout=90), outputs["tool_function_names"])
    with serve_http(build_gateway(backend), port=args.port) as url:
        print(f"MCP gateway on {url} (contact id in request metadata: {CONTACT_META_KEY}). Ctrl-C to stop.")
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
