# ADR 0002: One tool contract, behind an MCP gateway, one function per tool

Status: accepted, 2026-11-28

## Context

Amazon Connect's orchestrator AI agent calls MCP tools, and third-party tools reach it
as MCP servers through Amazon Bedrock AgentCore Gateway. The same contact centre takes
voice and chat. The tools here could have been built three ways: as flow logic that the
agent returns to at every step, as functions wired separately for each channel, or as
one MCP surface.

## Decision

- **One contract.** `src/contact_tools/specs.py` defines the six tools: names,
  descriptions, input schemas. Everything else is derived from it. `make schemas`
  writes `infra/tool_schemas.json`, which the AgentCore module reads to define the
  gateway targets, and `flows/ai-agent/self-service-agent.json`, the AI agent's tool
  wiring. The local gateway lists the same specs. A unit test fails if a generated file
  is stale.
- **Behind a gateway, as MCP.** In production the six functions are Lambda targets on
  an AgentCore gateway whose inbound authoriser trusts the Connect instance's discovery
  document and one audience. Locally `src/contact_agent/gateway` is an MCP server over
  the same functions, served on loopback. The agent connects to either the same way.
- **One Lambda function per tool.** Each has its own role. `get_balance` can read an
  account and update its own contact's session; it cannot write an account, read the
  verification pepper or publish a one-time code. Only `verify_identity` can do the
  last two.
- **Voice and chat share it.** Nothing in a tool depends on the channel. The channel
  shows up in the session and the contact record, and in how the agent phrases things.

## Consequences

- Adding a tool is one entry in `specs.py`, one handler, one block in
  `infra/modules/tools`, and `make schemas`.
- The gateway is a real network hop with its own timeout. Tools are kept to a few
  DynamoDB calls, and a failed or timed-out call comes back as a retryable error the
  guard handles in one place.
- Six functions cost more cold starts than one. For a contact centre the trade is
  worth it: the blast radius of a bug in a read tool is a read.
- The model-facing schemas are deliberately flat (strings and booleans), which is also
  what the gateway's inline tool schema expresses directly.
