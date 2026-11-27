"""Where a gateway tool call goes.

`LambdaBackend` invokes the deployed function for the tool, which is what an AgentCore
Gateway Lambda target does. `InProcessBackend` calls the same handler code directly and
is used by the unit tests. Both return the tool layer's result envelope; a transport
failure is reported in that envelope too, so the agent's guard sees one shape.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, Protocol

from botocore.exceptions import BotoCoreError, ClientError

from contact_tools.handlers import Deps, Result, error, run_tool


class ToolBackend(Protocol):
    def invoke(self, tool: str, arguments: Mapping[str, Any]) -> Result: ...


class InProcessBackend:
    def __init__(self, deps: Deps) -> None:
        self._deps = deps

    def invoke(self, tool: str, arguments: Mapping[str, Any]) -> Result:
        return run_tool(self._deps, tool, arguments)


class LambdaBackend:
    """Synchronous Lambda invocation, one function per tool."""

    def __init__(self, lambda_client: Any, function_names: Mapping[str, str]) -> None:
        self._lambda = lambda_client
        self._functions = dict(function_names)

    def invoke(self, tool: str, arguments: Mapping[str, Any]) -> Result:
        function = self._functions.get(tool)
        if function is None:
            return error("unknown_tool", f"No tool named {tool}.", retryable=False)
        try:
            response = self._lambda.invoke(FunctionName=function, Payload=json.dumps(dict(arguments)).encode())
            payload = json.loads(response["Payload"].read() or b"null")
        except (BotoCoreError, ClientError) as exc:
            return error("unavailable", f"The tool could not be reached ({type(exc).__name__}).", retryable=True)
        except ValueError:
            return error("bad_response", "The tool returned something that is not JSON.", retryable=True)
        if response.get("FunctionError") or not _is_envelope(payload):
            return error("function_error", "The tool failed while running.", retryable=True)
        result: Result = payload
        return result


def _is_envelope(payload: object) -> bool:
    return isinstance(payload, dict) and payload.get("status") in ("ok", "refused", "error") and "code" in payload
