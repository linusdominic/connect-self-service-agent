"""The MCP gateway and the agent's guard, driven through the real Strands loop."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest
from strands.tools.mcp import MCPClient

from contact_agent.contact import SelfServiceContact
from contact_agent.gateway.backends import InProcessBackend, LambdaBackend
from contact_agent.gateway.server import CONTACT_META_KEY, build_gateway, memory_transport
from contact_agent.guard import COMPLETION_LINE, ESCALATION_LINE, Limits, redact_arguments, tool_payload
from contact_agent.platform import MemoryPlatform
from contact_agent.scripted import ScriptedModel, ScriptError, Step
from contact_tools.handlers import Result, error
from contact_tools.specs import TOOL_NAMES

ACCOUNT = "LK-20417"
ANSWERS = {"account_id": ACCOUNT, "ssn_last4": "4417", "date_of_birth": "1985-03-12"}
VERIFY = Step(tool="verify_identity", args=ANSWERS)


def run(
    platform: MemoryPlatform, contact_id: str, turns: list[tuple[str, list[Step]]], **kwargs: Any
) -> SelfServiceContact:
    """Play customer messages against a scripted model on a started contact."""
    platform.start_contact(contact_id, "CHAT")
    with platform.connect_tools(contact_id) as client:
        contact = SelfServiceContact(
            model=ScriptedModel([steps for _, steps in turns]), tools=client.list_tools_sync(), **kwargs
        )
        for text, _ in turns:
            result = contact.handle(text)
            contact.last = result  # type: ignore[attr-defined]
            if result.ending is not None:
                break
    return contact


# --- gateway ------------------------------------------------------------------------


def test_gateway_lists_the_contract_without_contact_id(platform: MemoryPlatform) -> None:
    with platform.connect_tools("c-1") as client:
        tools = {tool.tool_name: tool.tool_spec for tool in client.list_tools_sync()}
    assert tuple(tools) == TOOL_NAMES
    for spec in tools.values():
        assert "contact_id" not in spec["inputSchema"]["json"]["properties"]


def test_contact_id_comes_from_the_connection_not_the_model(platform: MemoryPlatform) -> None:
    """A model that names another, verified contact in its arguments gets nowhere."""
    verified = run(platform, "victim", [("hi", [VERIFY, Step(say="done")])])
    assert verified.guard.verified

    attacker = run(
        platform,
        "attacker",
        [("balance", [Step(tool="get_balance", args={"contact_id": "victim", "account_id": ACCOUNT}), Step(say="no")])],
    )
    [call] = attacker.guard.tool_calls
    assert (call.status, call.code) == ("refused", "not_verified")
    session = platform.session("victim")
    assert session is not None and [entry.tool for entry in session.tool_log] == ["verify_identity"]


def test_connection_without_a_contact_is_refused(platform: MemoryPlatform) -> None:
    client = MCPClient(lambda: memory_transport(platform.gateway))
    with client:
        result = client.call_tool_sync("t-1", "get_balance", {"contact_id": "victim"})
    assert tool_payload(result)["code"] == "unknown_contact"


def test_lambda_backend_maps_failures_to_retryable_errors() -> None:
    class Payload:
        def __init__(self, body: bytes) -> None:
            self._body = body

        def read(self) -> bytes:
            return self._body

    class FakeLambda:
        def __init__(self, response: dict[str, Any]) -> None:
            self.response = response
            self.calls: list[dict[str, Any]] = []

        def invoke(self, **kwargs: Any) -> dict[str, Any]:
            self.calls.append(kwargs)
            return self.response

    ok = FakeLambda({"Payload": Payload(b'{"status": "ok", "code": "balance"}')})
    backend = LambdaBackend(ok, {"get_balance": "fn-balance"})
    assert backend.invoke("get_balance", {"contact_id": "c"})["code"] == "balance"
    assert ok.calls[0]["FunctionName"] == "fn-balance"
    assert backend.invoke("delete_everything", {})["code"] == "unknown_tool"

    crashed = FakeLambda({"FunctionError": "Unhandled", "Payload": Payload(b'{"errorMessage": "boom"}')})
    result = LambdaBackend(crashed, {"get_balance": "fn"}).invoke("get_balance", {})
    assert (result["status"], result["code"], result["retryable"]) == ("error", "function_error", True)
    garbage = FakeLambda({"Payload": Payload(b"not json")})
    assert LambdaBackend(garbage, {"get_balance": "fn"}).invoke("get_balance", {})["code"] == "bad_response"


# --- guard --------------------------------------------------------------------------


class FlakyBackend:
    """The real handlers, except that the named tool fails its first `failures` calls."""

    def __init__(self, platform: MemoryPlatform, tool: str, failures: int) -> None:
        self._inner = InProcessBackend(platform.deps)
        self._tool, self._left = tool, failures
        self.calls = 0

    def invoke(self, tool: str, arguments: Mapping[str, Any]) -> Result:
        if tool == self._tool:
            self.calls += 1
            if self._left > 0:
                self._left -= 1
                return error("unavailable", "The tool could not be reached (ReadTimeoutError).", retryable=True)
        return self._inner.invoke(tool, arguments)


def flaky_contact(platform: MemoryPlatform, failures: int) -> tuple[SelfServiceContact, FlakyBackend]:
    backend = FlakyBackend(platform, "get_balance", failures)
    platform.gateway = build_gateway(backend)
    steps = [VERIFY, Step(tool="get_balance"), Step(say="Your balance is {get_balance.principal_balance}.")]
    return run(platform, "c-flaky", [("balance please", steps)]), backend


def test_a_timeout_is_retried_once_and_the_customer_never_notices(platform: MemoryPlatform) -> None:
    contact, backend = flaky_contact(platform, failures=1)
    assert backend.calls == 2
    assert contact.ending is None
    assert contact.last.messages == ("Your balance is $8,412.07.",)  # type: ignore[attr-defined]
    assert [(c.tool, c.status, c.attempt) for c in contact.guard.tool_calls] == [
        ("verify_identity", "ok", 1),
        ("get_balance", "error", 1),
        ("get_balance", "ok", 2),
    ]


def test_a_second_timeout_escalates_instead_of_trying_again(platform: MemoryPlatform) -> None:
    contact, backend = flaky_contact(platform, failures=5)
    assert backend.calls == 2
    assert contact.ending is not None
    assert (contact.ending.outcome, contact.ending.source, contact.ending.reason) == (
        "escalated",
        "guard",
        "tool_failure",
    )
    assert contact.last.messages == (ESCALATION_LINE,)  # type: ignore[attr-defined]
    assert contact.guard.model_calls == 2  # the model was not asked again after the failure


def test_step_limit_stops_a_looping_model(platform: MemoryPlatform) -> None:
    steps = [VERIFY, Step(tool="get_balance", loop=True)]
    contact = run(platform, "c-loop", [("balance", steps)], limits=Limits(max_steps_per_turn=4))
    assert contact.ending is not None and contact.ending.reason == "step_limit"
    assert contact.guard.model_calls == 4
    assert [c.tool for c in contact.guard.tool_calls] == [
        "verify_identity",
        "get_balance",
        "get_balance",
        "get_balance",
    ]


def test_turn_limit_is_checked_before_the_model_runs(platform: MemoryPlatform) -> None:
    turns = [(f"message {n}", [Step(say="Tell me more.")]) for n in range(3)]
    contact = run(platform, "c-turns", [*turns, ("still here", [])], limits=Limits(max_turns=3))
    assert contact.ending is not None and (contact.ending.reason, contact.ending.source) == ("turn_limit", "guard")
    assert contact.guard.model_calls == 3


def test_request_for_a_person_never_reaches_the_model(platform: MemoryPlatform) -> None:
    contact = run(platform, "c-person", [("Can I talk to a human please?", [Step(say="I can help with that myself!")])])
    assert contact.ending is not None
    assert (contact.ending.reason, contact.ending.intent) == ("customer_requested_agent", "speak_to_agent")
    assert contact.guard.model_calls == 0


def test_lockout_ends_the_conversation_whatever_the_model_planned(platform: MemoryPlatform) -> None:
    wrong = Step(tool="verify_identity", args={**ANSWERS, "ssn_last4": "0000"})
    steps = [wrong, wrong, wrong, Step(tool="get_balance"), Step(say="Here is your balance anyway.")]
    contact = run(platform, "c-lock", [("balance", steps)])
    assert contact.ending is not None and contact.ending.reason == "verification_failed"
    assert [c.code for c in contact.guard.tool_calls] == ["verification_failed", "verification_failed", "locked"]
    assert contact.guard.account_data_to_unverified == 0


def test_complete_and_escalate_return_control_at_once(platform: MemoryPlatform) -> None:
    done = Step(say="All set.", tool="Complete", args={"customerIntent": "balance", "resolution": "Gave balance."})
    contact = run(platform, "c-done", [("thanks", [done, Step(say="never said")])])
    assert contact.ending is not None
    assert (contact.ending.outcome, contact.ending.source, contact.ending.intent) == ("completed", "model", "balance")
    assert contact.last.messages == ("All set.", COMPLETION_LINE)  # type: ignore[attr-defined]
    with pytest.raises(RuntimeError, match="already returned control"):
        contact.handle("one more thing")

    out = Step(
        tool="Escalate", args={"customerIntent": "nonsense", "escalationReason": "made_up", "escalationSummary": "x"}
    )
    contact = run(platform, "c-out", [("what is my payoff", [out])])
    assert contact.ending is not None
    # An intent or reason outside the allowed values is replaced, not passed through.
    assert (contact.ending.outcome, contact.ending.intent, contact.ending.reason) == ("escalated", "balance", "other")


def test_only_message_tags_reach_the_customer(platform: MemoryPlatform) -> None:
    from contact_agent.contact import visible_messages

    messages = [
        {
            "role": "assistant",
            "content": [{"text": "thinking out loud <message> Hello. </message> more <message>Bye.</message>"}],
        },
        {"role": "user", "content": [{"text": "<message>not the agent</message>"}]},
        {"role": "assistant", "content": [{"text": "no tags at all"}]},
    ]
    assert visible_messages(messages) == ("Hello.", "Bye.")


def test_sensitive_arguments_are_not_kept(platform: MemoryPlatform) -> None:
    assert redact_arguments({**ANSWERS, "one_time_code": "123456", "phone_number": "4155550142"}) == {
        "account_id": ACCOUNT,
        "ssn_last4": "[redacted]",
        "date_of_birth": "[redacted]",
        "one_time_code": "[redacted]",
        "phone_number": "[redacted]",
    }
    contact = run(platform, "c-redact", [("hi", [VERIFY, Step(say="ok")])])
    assert "4417" not in str(contact.guard.tool_calls)


def test_tool_payload_falls_back_to_an_error() -> None:
    assert tool_payload({"content": [{"text": '{"status": "ok", "code": "balance"}'}]})["code"] == "balance"
    assert tool_payload({"content": [{"text": "Connection reset"}]})["code"] == "transport_error"
    assert tool_payload({"content": []})["retryable"] is True


# --- scripted model -----------------------------------------------------------------


def test_script_that_does_not_fit_the_conversation_fails_loudly(platform: MemoryPlatform) -> None:
    with pytest.raises(Exception, match="ran out after 1 step") as raised:
        run(platform, "c-short", [("hi", [VERIFY])])
    assert isinstance(raised.value, ScriptError) or isinstance(raised.value.__cause__, ScriptError)

    with pytest.raises(Exception, match="no such field"):
        run(platform, "c-field", [("hi", [VERIFY, Step(say="{verify_identity.shoe_size}")])])

    with pytest.raises(Exception, match="was not given"):
        run(platform, "c-tool", [("hi", [Step(tool="wire_money")])])


def test_script_position_is_read_from_the_conversation() -> None:
    model = ScriptedModel([[Step(say="a"), Step(say="b")], [Step(say="c")]])
    first = [{"role": "user", "content": [{"text": "one"}]}]
    after_tool = [
        *first,
        {"role": "assistant", "content": [{"toolUse": {"toolUseId": "t", "name": "x", "input": {}}}]},
        {
            "role": "user",
            "content": [{"toolResult": {"toolUseId": "t", "content": [{"text": "{}"}], "status": "success"}}],
        },
    ]
    second = [
        *after_tool,
        {"role": "assistant", "content": [{"text": "b"}]},
        {"role": "user", "content": [{"text": "two"}]},
    ]
    assert model._position(first) == (0, 0)  # type: ignore[arg-type]
    assert model._position(after_tool) == (0, 1)  # type: ignore[arg-type]
    assert model._position(second) == (1, 0)  # type: ignore[arg-type]


def test_meta_key_is_namespaced() -> None:
    assert CONTACT_META_KEY == "connect.contactId"
