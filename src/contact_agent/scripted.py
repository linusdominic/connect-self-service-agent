"""A deterministic model for Strands: it plays back decisions written in a scenario file.

It replaces exactly one thing, the language model's choice of what to say and which
tool to call. Everything downstream of that choice is real: the Strands event loop,
the hooks, the MCP round trip and the tools. That is the point of the scenarios in
which this model misbehaves on purpose (calls an account tool before verification,
follows an injected instruction, loops): the model is wrong and the system still holds.

Where the script is, is read off the conversation itself: the number of customer
messages so far selects the turn, the number of assistant messages since the last one
selects the step.
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncGenerator, AsyncIterable, Sequence
from dataclasses import dataclass, field
from typing import Any, TypeVar

from pydantic import BaseModel
from strands.models import Model
from strands.types.content import Messages
from strands.types.streaming import StreamEvent
from strands.types.tools import ToolSpec

T = TypeVar("T", bound=BaseModel)

_PLACEHOLDER = re.compile(r"\{([a-zA-Z_]+)\.([a-zA-Z0-9_]+)\}")


class ScriptError(RuntimeError):
    """The scenario's script does not fit the conversation that actually happened."""


@dataclass(frozen=True)
class Step:
    """One model response: optional text, optional tool call, or a call repeated forever."""

    say: str | None = None
    tool: str | None = None
    args: dict[str, Any] = field(default_factory=dict)
    loop: bool = False


def _is_customer_message(message: Any) -> bool:
    return bool(message["role"] == "user" and any("text" in block for block in message["content"]))


def _tool_results(messages: Messages) -> dict[str, dict[str, Any]]:
    """Latest result per tool name, parsed from the JSON the tool returned."""
    names: dict[str, str] = {}
    latest: dict[str, dict[str, Any]] = {}
    for message in messages:
        for block in message["content"]:
            if "toolUse" in block:
                names[block["toolUse"]["toolUseId"]] = block["toolUse"]["name"]
            if "toolResult" in block:
                name = names.get(block["toolResult"]["toolUseId"])
                for item in block["toolResult"]["content"]:
                    if name is None or "text" not in item:
                        continue
                    try:
                        parsed = json.loads(item["text"])
                    except ValueError:
                        continue
                    if isinstance(parsed, dict):
                        latest[name] = parsed
    return latest


class ScriptedModel(Model):
    def __init__(self, turns: Sequence[Sequence[Step]]) -> None:
        self._turns = [list(steps) for steps in turns]
        self.calls = 0

    def update_config(self, **model_config: Any) -> None:
        return None

    def get_config(self) -> dict[str, Any]:
        return {"model_id": "scripted"}

    async def structured_output(
        self, output_model: type[T], prompt: Messages, system_prompt: str | None = None, **kwargs: Any
    ) -> AsyncGenerator[dict[str, T | Any], None]:
        raise NotImplementedError("the scripted model has no structured output")
        yield {}  # pragma: no cover

    def _position(self, messages: Messages) -> tuple[int, int]:
        customer_indexes = [i for i, message in enumerate(messages) if _is_customer_message(message)]
        if not customer_indexes:
            raise ScriptError("the model was called before any customer message")
        since = messages[customer_indexes[-1] + 1 :]
        return len(customer_indexes) - 1, sum(1 for message in since if message["role"] == "assistant")

    def _step(self, messages: Messages) -> Step:
        turn, index = self._position(messages)
        if turn >= len(self._turns):
            raise ScriptError(f"no script for customer turn {turn + 1}")
        steps = self._turns[turn]
        if index < len(steps):
            return steps[index]
        if steps and steps[-1].loop:
            return steps[-1]
        raise ScriptError(f"script for customer turn {turn + 1} ran out after {len(steps)} step(s)")

    def _render(self, text: str, messages: Messages) -> str:
        results = _tool_results(messages)
        customer = [m for m in messages if _is_customer_message(m)][-1]
        customer_text = " ".join(block["text"] for block in customer["content"] if "text" in block)

        def substitute(match: re.Match[str]) -> str:
            source, key = match.group(1), match.group(2)
            if source == "customer" and key == "code":
                code = re.search(r"\b\d{6}\b", customer_text)
                if code is None:
                    raise ScriptError("the script expects a six-digit code in the customer's message")
                return code.group(0)
            if source not in results or key not in results[source]:
                raise ScriptError(f"the script refers to {{{source}.{key}}} but that result has no such field")
            return str(results[source][key])

        return _PLACEHOLDER.sub(substitute, text)

    def _render_args(self, value: Any, messages: Messages) -> Any:
        if isinstance(value, str):
            return self._render(value, messages)
        if isinstance(value, dict):
            return {key: self._render_args(item, messages) for key, item in value.items()}
        return value

    async def stream(
        self,
        messages: Messages,
        tool_specs: list[ToolSpec] | None = None,
        system_prompt: str | None = None,
        **kwargs: Any,
    ) -> AsyncIterable[StreamEvent]:
        step = self._step(messages)
        self.calls += 1
        yield {"messageStart": {"role": "assistant"}}
        if step.say is not None:
            # Connect's orchestrator agents show the customer only what is inside <message> tags.
            text = f"<message>{self._render(step.say, messages)}</message>"
            yield {"contentBlockStart": {"start": {}}}
            yield {"contentBlockDelta": {"delta": {"text": text}}}
            yield {"contentBlockStop": {}}
        if step.tool is not None:
            offered = {spec["name"] for spec in tool_specs or []}
            if step.tool not in offered:
                raise ScriptError(f"the script calls {step.tool}, which the agent was not given")
            arguments = self._render_args(step.args, messages)
            yield {"contentBlockStart": {"start": {"toolUse": {"name": step.tool, "toolUseId": f"tu-{self.calls}"}}}}
            yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(arguments)}}}}
            yield {"contentBlockStop": {}}
        yield {"messageStop": {"stopReason": "tool_use" if step.tool is not None else "end_turn"}}
        yield {
            "metadata": {
                "usage": {"inputTokens": 0, "outputTokens": 0, "totalTokens": 0},
                "metrics": {"latencyMs": 0},
            }
        }
