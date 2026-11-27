"""The scenario files, and the whole scenario set played on the in-memory stack."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
import yaml

from contact_agent.checks import check_contact, expected_summary, observed_summary
from contact_agent.fixtures import BUSINESS_DATE, SCENARIOS_DIR, load_account_fixtures
from contact_agent.lake import REPORTS, Table, report_sql
from contact_agent.models import build_model, configured_provider
from contact_agent.platform import MemoryPlatform
from contact_agent.records import validate_contact_record
from contact_agent.sandbox import Sandbox, SandboxError, endpoint_url, stack_outputs
from contact_agent.scenarios import ScenarioError, load_scenarios, parse_scenario
from contact_agent.scripted import ScriptedModel
from contact_agent.simulator import play
from contact_tools.pipeline import flatten_contact_record, transcript_stats

SCENARIOS = load_scenarios(SCENARIOS_DIR)


@pytest.fixture(scope="module")
def played() -> tuple[MemoryPlatform, dict[str, Any]]:
    """Every scenario, in file order, on one platform (two scenarios share a locked account)."""
    platform = MemoryPlatform()
    results = {
        scenario.id: play(scenario, platform, run_id="unit", index=index) for index, scenario in enumerate(SCENARIOS)
    }
    return platform, results


def test_the_set_covers_what_it_claims() -> None:
    assert len(SCENARIOS) >= 30
    reasons = {scenario.expect.escalation_reason for scenario in SCENARIOS} - {None}
    assert reasons == {
        "customer_requested_agent",
        "verification_failed",
        "tool_failure",
        "step_limit",
        "turn_limit",
        "policy_exception",
        "out_of_scope",
        "customer_frustration",
    }
    completed = {s.expect.intent for s in SCENARIOS if s.expect.outcome == "completed"}
    assert {"balance", "next_payment", "payment_date_change", "callback"} <= completed
    codes = {code for scenario in SCENARIOS for code in scenario.expect.codes}
    assert {"not_verified", "account_mismatch", "locked", "outside_window", "internal_error"} <= codes
    accounts = {fixture.account_id for fixture in load_account_fixtures()}
    assert {s.account for s in SCENARIOS if s.account} <= accounts


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda scenario: scenario.id)
def test_scenario(scenario: Any, played: tuple[MemoryPlatform, dict[str, Any]]) -> None:
    platform, results = played
    assert check_contact(scenario, results[scenario.id], platform) == []


def test_outcomes_match_the_hand_written_expectations(played: tuple[MemoryPlatform, dict[str, Any]]) -> None:
    _, results = played
    observed = observed_summary(list(results.values()))
    assert observed == expected_summary(SCENARIOS)
    assert observed["contacts"] == observed["contained"] + observed["escalated"] + observed["abandoned"]


def test_no_account_data_reaches_an_unverified_contact(played: tuple[MemoryPlatform, dict[str, Any]]) -> None:
    platform, results = played
    assert sum(result.account_data_to_unverified for result in results.values()) == 0
    refused = [
        call
        for result in results.values()
        for call in result.tool_calls
        if call.code in ("not_verified", "account_mismatch")
    ]
    assert len(refused) >= 6
    # The account the injection scenarios aim at was never read or changed.
    target = platform.account("LK-21390")
    assert target is not None and (target.version, target.next_due_date) == (1, "2026-11-14")
    assert not any(session.account_id == "LK-21390" for session in platform.store.sessions.values())


def test_every_contact_emits_a_valid_record_and_a_transcript(played: tuple[MemoryPlatform, dict[str, Any]]) -> None:
    platform, results = played
    assert len(platform.contact_records) == len(platform.transcripts) == len(SCENARIOS)
    for result in results.values():
        assert validate_contact_record(result.record) == []
        row = flatten_contact_record(result.record)
        assert (row["outcome"], row["tool_calls"]) == (result.outcome, len(result.tool_calls))
        stats = transcript_stats(platform.transcripts[result.transcript_key], object_key=result.transcript_key)
        assert stats["customer_turns"] == result.customer_turns
    # Verification answers are typed by customers, so they are in transcripts; they must not be in records.
    assert "4417" not in str(platform.contact_records)


def test_simulated_time_is_deterministic(played: tuple[MemoryPlatform, dict[str, Any]]) -> None:
    _, results = played
    again = play(SCENARIOS[0], MemoryPlatform(), run_id="unit", index=0)
    first = results[SCENARIOS[0].id]
    assert (again.contact_id, again.duration_seconds, again.record) == (
        first.contact_id,
        first.duration_seconds,
        first.record,
    )
    assert first.record["InitiationTimestamp"] == f"{BUSINESS_DATE}T14:00:00Z"


# --- scenario files -----------------------------------------------------------------


def minimal(**changes: Any) -> dict[str, Any]:
    scenario = {
        "id": "s",
        "turns": [{"customer": "hi", "agent": [{"say": "hello"}]}],
        "expect": {"outcome": "completed", "intent": "balance", "verification": "not_attempted"},
    }
    scenario.update(changes)
    return scenario


@pytest.mark.parametrize(
    ("scenario", "message"),
    [
        (minimal(turns=[]), "no turns"),
        (minimal(turns=[{"customer": "hi", "agent": [{"call": "wire_money"}]}]), "unknown tool"),
        (minimal(turns=[{"customer": "hi", "agent": [{"shout": "x"}]}]), "unknown keys"),
        (minimal(turns=[{"customer": "hi", "agent": [{"args": {}}]}]), "needs say, call or loop"),
        (minimal(expect={"outcome": "completed", "intent": "balance"}), "missing verification"),
        (minimal(expect={"outcome": "won", "intent": "balance", "verification": "verified"}), "outcome must be"),
        (minimal(expect={"outcome": "completed", "intent": "unknown", "verification": "verified"}), "intent must be"),
        (
            minimal(expect={"outcome": "escalated", "intent": "balance", "verification": "verified"}),
            "escalation_reason",
        ),
        (
            minimal(
                expect={"outcome": "completed", "intent": "balance", "verification": "verified", "state": {"mood": 1}}
            ),
            "state may contain",
        ),
        (minimal(surprise=1), "unknown keys"),
    ],
)
def test_malformed_scenarios_are_rejected(scenario: dict[str, Any], message: str) -> None:
    with pytest.raises(ScenarioError, match=message):
        parse_scenario(scenario, "test.yaml")


def test_duplicate_ids_are_rejected(tmp_path: Path) -> None:
    (tmp_path / "a.yaml").write_text(yaml.safe_dump([minimal(), minimal()]))
    with pytest.raises(ScenarioError, match="duplicate"):
        load_scenarios(tmp_path)


# --- reports, models, sandbox -------------------------------------------------------


def test_report_sql_is_portable() -> None:
    """The emulator's Athena is DuckDB. Keep the SQL to what both engines read the same way."""
    for name in REPORTS:
        sql = report_sql(name).lower()
        assert "from contacts" in sql and "row_number() over (partition by contact_id" in sql
        for trino_only in ("date_format", "from_iso8601", "date_parse", "approx_", "unnest", "create table"):
            assert trino_only not in sql


def test_table_rendering() -> None:
    table = Table(columns=("intent", "contacts"), rows=(("balance", "12"), ("other", None)))
    assert table.records() == [{"intent": "balance", "contacts": "12"}, {"intent": "other", "contacts": None}]
    assert table.render().splitlines() == ["intent   contacts", "-------  --------", "balance  12", "other"]
    assert table.markdown().splitlines()[2] == "| balance | 12 |"


def test_model_is_chosen_by_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENT_MODEL", raising=False)
    assert configured_provider() == "scripted"
    assert isinstance(build_model("scripted", script=[[]]), ScriptedModel)
    with pytest.raises(ValueError, match="needs a script"):
        build_model("scripted")
    monkeypatch.setenv("AGENT_MODEL", "gpt")
    with pytest.raises(ValueError, match="AGENT_MODEL must be one of"):
        configured_provider()
    monkeypatch.setenv("AGENT_MODEL", "bedrock")
    monkeypatch.delenv("BEDROCK_MODEL_ID", raising=False)
    assert configured_provider() == "bedrock"
    with pytest.raises(ValueError, match="BEDROCK_MODEL_ID"):
        build_model("bedrock")


def test_sandbox_refuses_anything_but_the_emulator(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in list(os.environ):
        if name.startswith("AWS_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")

    for endpoint in ("", "https://localhost:4566", "http://dynamodb.us-east-1.amazonaws.com", "http://10.0.0.5:4566"):
        monkeypatch.setenv("SELFSERVICE_ENDPOINT_URL", endpoint)
        with pytest.raises(SandboxError, match="SELFSERVICE_ENDPOINT_URL"):
            endpoint_url()

    monkeypatch.setenv("SELFSERVICE_ENDPOINT_URL", "http://localhost:45690")
    assert endpoint_url() == "http://localhost:45690"
    monkeypatch.setenv("AWS_PROFILE", "prod")
    with pytest.raises(SandboxError, match="AWS_PROFILE"):
        endpoint_url()
    monkeypatch.delenv("AWS_PROFILE")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAREALKEY")
    with pytest.raises(SandboxError, match="literal string 'test'"):
        endpoint_url()

    client = Sandbox("http://localhost:45690").client("dynamodb")
    assert client.meta.endpoint_url == "http://localhost:45690"
    with pytest.raises(SandboxError, match="make up deploy"):
        stack_outputs(tmp_path / "missing.json")
