"""Static checks on the Amazon Connect flow files in flows/.

    uv run python -m contact_agent.flowlint

Amazon Connect cannot run locally, so a flow is checked the way a config file is:

    structure      valid JSON, a start action that exists, unique identifiers, only
                   action types this repository knows how to reason about
    transitions    every NextAction (default, conditional, error) names an action that
                   exists; every action is reachable; only a disconnect ends the flow
    placeholders   every ${name} is supplied by the Terraform that renders the flow, and
                   every Lambda ARN it supplies is also associated with the instance
    contracts      the flow branches on every return-to-control tool, reads only session
                   attributes those tools define, reads only keys the session function
                   returns, and sets every contact attribute the pipeline reads
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

from contact_tools.records import Session
from contact_tools.session import summarize

from .control import RETURN_TO_CONTROL_TOOLS
from .fixtures import REPO_ROOT

FLOWS_DIR = REPO_ROOT / "flows"
CONNECT_MODULE = REPO_ROOT / "infra" / "modules" / "connect" / "main.tf"

ACTION_TYPES = frozenset(
    {
        "UpdateFlowLoggingBehavior",
        "InvokeLambdaFunction",
        "UpdateContactAttributes",
        "ConnectParticipantWithLexBot",
        "Compare",
        "UpdateContactTargetQueue",
        "TransferContactToQueue",
        "MessageParticipant",
        "DisconnectParticipant",
    }
)
# Contact attributes contact_tools/pipeline.py reads from a contact record.
PIPELINE_ATTRIBUTES = frozenset(
    {
        "outcome",
        "customerIntent",
        "verified",
        "verificationOutcome",
        "verificationAttempts",
        "escalationReason",
        "toolCalls",
        "toolRefusals",
        "toolErrors",
    }
)
RETURN_TOOL_ATTRIBUTE = "$.Lex.SessionAttributes.Tool"

_PLACEHOLDER = re.compile(r"\$\{([a-zA-Z_][a-zA-Z0-9_]*)\}")
_LEX_ATTRIBUTE = re.compile(r"\$\.Lex\.SessionAttributes\.([A-Za-z0-9_]+)")
_EXTERNAL = re.compile(r"\$\.External\.([A-Za-z0-9_]+)")
_TEMPLATE_CALL = re.compile(r'templatefile\(\s*"[^"]*?/([A-Za-z0-9_.-]+\.json)"\s*,\s*\{(.*?)\}\s*\)', re.DOTALL)
_ASSIGNMENT = re.compile(r"^\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*(.+?)\s*$", re.MULTILINE)
_ASSOCIATION = re.compile(r'resource\s+"aws_connect_lambda_function_association"\s+"[^"]+"\s*\{(.*?)\n\}', re.DOTALL)


def terraform_template_variables(terraform: str) -> dict[str, dict[str, str]]:
    """Flow file name -> {placeholder: Terraform expression}, from templatefile() calls."""
    return {name: dict(_ASSIGNMENT.findall(body)) for name, body in _TEMPLATE_CALL.findall(terraform)}


def terraform_associated_functions(terraform: str) -> set[str]:
    """Terraform expressions passed as function_arn to a Lambda function association."""
    expressions = set()
    for body in _ASSOCIATION.findall(terraform):
        expressions |= {value for key, value in _ASSIGNMENT.findall(body) if key == "function_arn"}
    return expressions


def _targets(action: dict[str, Any]) -> list[str]:
    transitions = action.get("Transitions") or {}
    targets = [transitions["NextAction"]] if "NextAction" in transitions else []
    targets += [entry.get("NextAction", "") for entry in transitions.get("Conditions", [])]
    targets += [entry.get("NextAction", "") for entry in transitions.get("Errors", [])]
    return targets


def lint_flow(text: str, *, name: str, terraform: str) -> list[str]:
    """Problems with one flow file. Empty means it passed."""
    try:
        flow = json.loads(text)
    except ValueError as exc:
        return [f"not valid JSON: {exc}"]
    problems: list[str] = []
    actions = flow.get("Actions")
    if not isinstance(flow, dict) or not isinstance(actions, list) or not actions:
        return ["no Actions list"]
    if not flow.get("Version"):
        problems.append("no Version")

    identifiers = [action.get("Identifier") for action in actions]
    by_id = {action.get("Identifier"): action for action in actions}
    for identifier in sorted({i for i in identifiers if identifiers.count(i) > 1}, key=str):
        problems.append(f"duplicate identifier {identifier}")
    start = flow.get("StartAction")
    if start not in by_id:
        problems.append(f"StartAction {start!r} is not an action")

    for action in actions:
        identifier = action.get("Identifier")
        if not identifier:
            problems.append("an action has no Identifier")
        if action.get("Type") not in ACTION_TYPES:
            problems.append(f"{identifier}: unknown action type {action.get('Type')!r}")
        if not isinstance(action.get("Parameters"), dict) or not isinstance(action.get("Transitions"), dict):
            problems.append(f"{identifier}: needs Parameters and Transitions objects")
            continue
        for target in _targets(action):
            if target not in by_id:
                problems.append(f"{identifier}: transition to {target!r}, which does not exist")
        if not _targets(action) and action.get("Type") != "DisconnectParticipant":
            problems.append(f"{identifier}: the flow can stop here without disconnecting")

    # Reachability from the start action.
    seen: set[str] = set()
    frontier: list[str] = [str(start)] if start in by_id else []
    while frontier:
        current = frontier.pop()
        if current in seen:
            continue
        seen.add(current)
        frontier.extend(target for target in _targets(by_id[current]) if target in by_id)
    problems += [f"{identifier}: unreachable" for identifier in by_id if identifier not in seen and identifier]

    # Placeholders against the Terraform that renders this file.
    supplied = terraform_template_variables(terraform).get(name)
    used = set(_PLACEHOLDER.findall(text))
    if supplied is None:
        problems.append(f"no templatefile() call renders {name}")
        supplied = {}
    problems += [f"placeholder ${{{p}}} is not supplied by Terraform" for p in sorted(used - set(supplied))]
    problems += [f"Terraform supplies {p}, which the flow does not use" for p in sorted(set(supplied) - used)]
    associated = terraform_associated_functions(terraform)
    for action in actions:
        if action.get("Type") != "InvokeLambdaFunction":
            continue
        arn = str((action.get("Parameters") or {}).get("LambdaFunctionARN", ""))
        match = _PLACEHOLDER.fullmatch(arn)
        if match is None:
            problems.append(f"{action.get('Identifier')}: LambdaFunctionARN must be a ${{placeholder}}, got {arn!r}")
        elif supplied.get(match.group(1)) not in associated:
            problems.append(f"{action.get('Identifier')}: {arn} is not associated with the Connect instance")

    # Contracts with the agent's tools, the session function and the pipeline.
    handled: set[str] = set()
    for action in actions:
        parameters = action.get("Parameters") or {}
        if action.get("Type") == "Compare" and parameters.get("ComparisonValue") == RETURN_TOOL_ATTRIBUTE:
            for condition in (action.get("Transitions") or {}).get("Conditions", []):
                handled |= set((condition.get("Condition") or {}).get("Operands", []))
    problems += [f"no branch for return-to-control tool {t}" for t in sorted(set(RETURN_TO_CONTROL_TOOLS) - handled)]
    problems += [f"branch for unknown tool {t!r}" for t in sorted(handled - set(RETURN_TO_CONTROL_TOOLS))]

    tool_parameters = {"Tool"}
    for definition in RETURN_TO_CONTROL_TOOLS.values():
        tool_parameters |= set(definition["input_schema"]["properties"])
    problems += [
        f"reads Lex session attribute {a}, which no return-to-control tool sets"
        for a in sorted(set(_LEX_ATTRIBUTE.findall(text)) - tool_parameters)
    ]
    session_keys = set(summarize(Session(contact_id="lint", channel="CHAT", started_at=0)))
    problems += [
        f"reads $.External.{key}, which the session function does not return"
        for key in sorted(set(_EXTERNAL.findall(text)) - session_keys)
    ]
    set_attributes: set[str] = set()
    for action in actions:
        if action.get("Type") == "UpdateContactAttributes":
            set_attributes |= set((action.get("Parameters") or {}).get("Attributes", {}))
    problems += [
        f"never sets contact attribute {a}, which the pipeline reads"
        for a in sorted(PIPELINE_ATTRIBUTES - set_attributes)
    ]
    return problems


def lint_all(flows_dir: Path = FLOWS_DIR, connect_module: Path = CONNECT_MODULE) -> dict[str, list[str]]:
    terraform = connect_module.read_text(encoding="utf-8")
    return {
        path.name: lint_flow(path.read_text(encoding="utf-8"), name=path.name, terraform=terraform)
        for path in sorted(flows_dir.glob("*.json"))
    }


def main() -> int:
    results = lint_all()
    for name, problems in results.items():
        print(f"{'ok  ' if not problems else 'FAIL'}  flows/{name}")
        for problem in problems:
            print(f"      - {problem}", file=sys.stderr)
    if not results:
        print("no flow files found", file=sys.stderr)
        return 1
    return 1 if any(results.values()) else 0


if __name__ == "__main__":
    raise SystemExit(main())
