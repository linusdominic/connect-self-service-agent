# ADR 0003: A contact simulator and a scripted model for development and CI

Status: accepted, 2026-11-28

## Context

Two things this system depends on cannot run on a laptop or in CI: Amazon Connect, and
a language model. The tool layer, the contact-record pipeline and the analytics are
ordinary AWS and can run on an emulator. The question is how to exercise the whole
path, every commit, without pretending the two missing parts are present.

## Decision

- **Amazon Connect is configuration, validated statically.** The instance, hours,
  queue, routing profile, flow, Lambda association, storage configs and security
  profile are Terraform in `infra/modules/connect`; the gateway is
  `infra/modules/agentcore`; the flow is JSON in `flows/`. Both Terraform roots pass
  `terraform validate`, and `src/contact_agent/flowlint.py` checks each flow: start
  action, every transition target, reachability, every `${placeholder}` supplied by
  Terraform, every Lambda ARN associated with the instance, a branch for each
  return-to-control tool, and that the flow sets the contact attributes the pipeline
  reads.
- **A simulator stands in for the channel.** `src/contact_agent/simulator.py` runs a
  chat contact through the same steps as the flow: invoke the session function, hand
  the conversation to the agent, invoke the session function again, branch on Complete
  or Escalate. It then writes what Connect would write: a contact record to the Kinesis
  stream and a transcript object to S3. Everything downstream is unaware of the
  difference.
- **A scripted model stands in for the language model.** `ScriptedModel` is a Strands
  `Model`. It plays the decisions written in a scenario file (say this, call that
  tool) and nothing else. The Strands event loop, the hooks, the MCP round trip, the
  Lambda functions and DynamoDB are real. Where it is in the script is derived from
  the conversation, so a guard that cuts a turn short does not desynchronise it.
- **The model is configuration.** `AGENT_MODEL=bedrock` swaps in `BedrockModel`; the
  scenarios then supply only the customer's side.
- **Scenarios carry hand-written expectations.** Outcome, intent, escalation reason,
  the tool calls that must succeed, the refusals the scenario is about, fragments the
  handoff summary must contain, and database state afterwards.

## Consequences

- The scripted model is most useful when it is wrong. Scenarios make it call an account
  tool before verification, obey an injected instruction, repeat a call forever and
  never act, and check that the tools and the guard hold.
- Containment measured this way is the share of the scenario set that ends without a
  person. It describes the scenarios. It says nothing about how often a real model on
  real traffic resolves a request, and the evaluation says so where it prints the
  number.
- A scenario whose script does not fit the conversation that actually happens fails
  loudly (`ScriptError`), so a change in tool behaviour cannot silently pass.
- Simulated timestamps make durations a property of the scenario: the same on every
  run, comparable between the simulator and the lake.
- The emulator lists Amazon Connect and AgentCore among its services. They are not
  used: accepting a control-plane call is not running a contact, and applying those
  modules locally would suggest otherwise.
