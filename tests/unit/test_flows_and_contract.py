"""Static checks on the Connect configuration, and that everything derived from the tool contract agrees."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from contact_agent.control import RETURN_TO_CONTROL_TOOLS
from contact_agent.export import AGENT_FILE, TOOL_SCHEMAS_FILE, generated_files, target_name
from contact_agent.fixtures import REPO_ROOT
from contact_agent.flowlint import (
    ACTION_TYPES,
    CONNECT_MODULE,
    FLOWS_DIR,
    lint_all,
    lint_flow,
    terraform_associated_functions,
    terraform_template_variables,
)
from contact_tools.handlers import HANDLERS
from contact_tools.specs import ACCOUNT_TOOLS, TOOL_SPECS, gateway_schema

FLOW = FLOWS_DIR / "inbound-self-service.json"
TERRAFORM = CONNECT_MODULE.read_text()


def flow() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(FLOW.read_text())
    return loaded


def lint(document: dict[str, Any], terraform: str = TERRAFORM) -> list[str]:
    return lint_flow(json.dumps(document), name=FLOW.name, terraform=terraform)


def action(document: dict[str, Any], identifier: str) -> dict[str, Any]:
    found: dict[str, Any] = next(a for a in document["Actions"] if a["Identifier"] == identifier)
    return found


# --- the flow files as committed ----------------------------------------------------


def test_every_flow_file_passes() -> None:
    results = lint_all()
    assert results and all(problems == [] for problems in results.values()), results


def test_the_flow_does_what_the_simulator_does() -> None:
    document = flow()
    assert document["StartAction"] == "enable-logging"
    assert {a["Type"] for a in document["Actions"]} <= ACTION_TYPES
    # Session started before the agent, summarised after it.
    lambdas = [a for a in document["Actions"] if a["Type"] == "InvokeLambdaFunction"]
    assert [a["Parameters"]["LambdaInvocationAttributes"]["action"] for a in lambdas] == ["start", "summary"]
    assert action(document, "start-session")["Transitions"]["NextAction"] == "mark-in-progress"
    assert action(document, "mark-in-progress")["Parameters"]["Attributes"] == {"outcome": "abandoned"}
    assert action(document, "self-service-agent")["Transitions"]["NextAction"] == "summarize-session"
    # Complete disconnects; Escalate, a lockout and a missing return tool all reach the queue.
    assert action(document, "mark-completed")["Transitions"]["NextAction"] == "disconnect"
    for identifier in ("mark-escalated", "mark-locked", "mark-no-return-tool", "mark-session-failed"):
        marked = action(document, identifier)
        assert marked["Parameters"]["Attributes"]["outcome"] == "escalated"
        assert marked["Transitions"]["NextAction"] == "set-escalation-queue"
    assert action(document, "set-escalation-queue")["Transitions"]["NextAction"] == "transfer-to-queue"


def test_terraform_supplies_the_placeholders() -> None:
    supplied = terraform_template_variables(TERRAFORM)
    assert set(supplied) == {FLOW.name}
    assert set(supplied[FLOW.name]) == set(re.findall(r"\$\{(\w+)\}", FLOW.read_text()))
    assert supplied[FLOW.name]["session_function_arn"] in terraform_associated_functions(TERRAFORM)


# --- the linter catches what it says it catches -------------------------------------


def test_invalid_json() -> None:
    assert lint_flow("{not json", name=FLOW.name, terraform=TERRAFORM)[0].startswith("not valid JSON")
    assert lint_flow("{}", name=FLOW.name, terraform=TERRAFORM) == ["no Actions list"]


def test_missing_start_action() -> None:
    document = flow()
    document["StartAction"] = "nowhere"
    assert "StartAction 'nowhere' is not an action" in lint(document)


def test_dangling_transition() -> None:
    document = flow()
    action(document, "mark-completed")["Transitions"]["NextAction"] = "hang-up"
    assert "mark-completed: transition to 'hang-up', which does not exist" in lint(document)
    document = flow()
    action(document, "check-return-tool")["Transitions"]["Conditions"][0]["NextAction"] = "gone"
    assert "check-return-tool: transition to 'gone', which does not exist" in lint(document)
    document = flow()
    action(document, "start-session")["Transitions"]["Errors"][0]["NextAction"] = "gone"
    assert "start-session: transition to 'gone', which does not exist" in lint(document)


def test_unreachable_duplicate_and_dead_end_actions() -> None:
    document = flow()
    document["Actions"].append(
        {"Identifier": "orphan", "Type": "DisconnectParticipant", "Parameters": {}, "Transitions": {}}
    )
    assert "orphan: unreachable" in lint(document)
    document["Actions"].append(dict(action(document, "disconnect")))
    assert "duplicate identifier disconnect" in lint(document)
    document = flow()
    action(document, "apologize")["Transitions"] = {}
    assert "apologize: the flow can stop here without disconnecting" in lint(document)


def test_unknown_action_type() -> None:
    document = flow()
    action(document, "apologize")["Type"] = "SendFax"
    assert "apologize: unknown action type 'SendFax'" in lint(document)


def test_lambda_arn_must_come_from_terraform_and_be_associated() -> None:
    document = flow()
    action(document, "start-session")["Parameters"]["LambdaFunctionARN"] = (
        "arn:aws:lambda:us-east-1:123456789012:function:x"
    )
    assert any("LambdaFunctionARN must be a ${placeholder}" in problem for problem in lint(document))

    document = flow()
    action(document, "summarize-session")["Parameters"]["LambdaFunctionARN"] = "${audit_function_arn}"
    problems = lint(document)
    assert "placeholder ${audit_function_arn} is not supplied by Terraform" in problems
    assert "summarize-session: ${audit_function_arn} is not associated with the Connect instance" in problems

    unassociated = TERRAFORM.replace('resource "aws_connect_lambda_function_association"', 'resource "aws_other_thing"')
    assert any("is not associated with the Connect instance" in problem for problem in lint(flow(), unassociated))
    unused = TERRAFORM.replace("escalation_queue_arn       =", "spare_arn = 1\n    escalation_queue_arn       =")
    assert "Terraform supplies spare_arn, which the flow does not use" in lint(flow(), unused)
    assert f"no templatefile() call renders {FLOW.name}" in lint(flow(), "")


def test_contract_with_the_agent_tools_the_session_function_and_the_pipeline() -> None:
    document = flow()
    action(document, "check-return-tool")["Transitions"]["Conditions"].pop()
    assert "no branch for return-to-control tool Escalate" in lint(document)

    document = flow()
    action(document, "check-return-tool")["Transitions"]["Conditions"][0]["Condition"]["Operands"] = ["Finish"]
    assert "branch for unknown tool 'Finish'" in lint(document)

    document = flow()
    action(document, "mark-escalated")["Parameters"]["Attributes"]["sentiment"] = "$.Lex.SessionAttributes.sentiment"
    assert "reads Lex session attribute sentiment, which no return-to-control tool sets" in lint(document)

    document = flow()
    action(document, "copy-session-summary")["Parameters"]["Attributes"]["creditScore"] = "$.External.creditScore"
    assert "reads $.External.creditScore, which the session function does not return" in lint(document)

    document = flow()
    del action(document, "copy-session-summary")["Parameters"]["Attributes"]["toolCalls"]
    assert "never sets contact attribute toolCalls, which the pipeline reads" in lint(document)


# --- one contract, three consumers --------------------------------------------------


def test_generated_files_are_up_to_date() -> None:
    for path, content in generated_files().items():
        assert path.read_text() == content, f"{path.name} is stale: run `make schemas`"


def test_gateway_targets_match_the_handlers() -> None:
    schemas = json.loads(TOOL_SCHEMAS_FILE.read_text())
    assert [schema["tool"] for schema in schemas] == list(HANDLERS) == list(TOOL_SPECS)
    for schema in schemas:
        properties = {p["name"]: p for p in schema["properties"]}
        assert properties["contact_id"]["required"] is True
        assert set(properties) - {"contact_id"} == set(TOOL_SPECS[schema["tool"]]["input_schema"]["properties"])
        assert re.fullmatch(r"[a-z-]+", schema["target"]) and schema["target"] == target_name(schema["tool"])
        assert {p["type"] for p in properties.values()} <= {"string", "boolean"}
    assert "contact_id" in gateway_schema("get_balance")["input_schema"]["required"]


def test_model_facing_schemas_never_offer_contact_id() -> None:
    for name, spec in TOOL_SPECS.items():
        assert "contact_id" not in spec["input_schema"]["properties"], name
        assert set(spec["input_schema"]["required"]) <= set(spec["input_schema"]["properties"])
    assert {"get_balance", "get_next_payment", "change_payment_date"} == ACCOUNT_TOOLS


def test_agent_wiring_file_matches_the_code() -> None:
    wiring = json.loads(AGENT_FILE.read_text())
    assert [tool["name"] for tool in wiring["mcpTools"]] == list(TOOL_SPECS)
    assert all(list(tool["boundInputs"]) == ["contact_id"] for tool in wiring["mcpTools"])
    assert {tool["name"] for tool in wiring["mcpTools"] if tool["requiresVerifiedContact"]} == ACCOUNT_TOOLS
    assert (
        [tool["name"] for tool in wiring["returnToControlTools"]]
        == list(RETURN_TO_CONTROL_TOOLS)
        == ["Complete", "Escalate"]
    )
    assert (REPO_ROOT / wiring["aiAgent"]["orchestrationPrompt"]).read_text().count("<message>") == 1


def test_terraform_roots_use_the_modules_the_readme_says() -> None:
    local = (REPO_ROOT / "infra/envs/local/main.tf").read_text()
    aws = (REPO_ROOT / "infra/envs/aws/main.tf").read_text()
    used = lambda text: set(re.findall(r'source\s*=\s*"\.\./\.\./modules/(\w+)"', text))  # noqa: E731
    assert used(local) == {"data", "tools", "pipeline"}
    assert used(aws) == {"data", "tools", "pipeline", "connect", "agentcore"}
    provider = (REPO_ROOT / "infra/envs/local/provider.tf").read_text()
    assert 'access_key = "test"' in provider and "skip_credentials_validation = true" in provider


@pytest.mark.parametrize("path", sorted(FLOWS_DIR.rglob("*.json")), ids=lambda path: path.name)
def test_flow_directory_json_is_valid(path: Any) -> None:
    json.loads(path.read_text())
