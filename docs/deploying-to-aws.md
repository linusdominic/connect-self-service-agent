# Deploying to AWS

`infra/envs/aws` is the production root. It composes five modules: `data`, `tools` and
`pipeline` (the same three the local root applies to the emulator), `agentcore` (the
gateway and its six Lambda targets) and `connect` (instance, hours, queue, routing
profile, inbound flow, Lambda association, storage configs, security profile).

Three pieces of the Amazon Connect setup are entered in the Connect admin site, because
the AWS provider version this repository pins has no resource for them: the
orchestrator AI agent, the conversational AI bot that fronts it, and the registration
of the gateway as an MCP server integration. The steps below put them in order. They
follow the Amazon Connect administrator guide, pages "Use agentic self-service",
"Enable AI agents to retrieve information and complete actions with MCP tools",
"Integrate an MCP server" and "Assign security profile permissions to AI agents", as
read on 28 November 2026.

## Before you start

- An AWS account and a role that can create the resources above. Set `aws_account_id`;
  the provider refuses any other account.
- A state bucket. Uncomment the `backend "s3"` block in `infra/envs/aws/versions.tf`.
- `make build` (writes `build/tools.zip`) and `make schemas` (writes
  `infra/tool_schemas.json`; committed, so only needed after changing a tool).
- Copy `terraform.tfvars.example` to `terraform.tfvars`.

## 1. Tool layer, pipeline, Connect instance, gateway

The flow needs the bot alias ARN, and the bot can only be created once the instance
exists. So the first apply leaves the flow out:

```bash
cd infra/envs/aws
terraform init
terraform apply \
  -target=module.data -target=module.tools -target=module.pipeline \
  -target=module.connect.aws_connect_instance.this \
  -target=module.connect.aws_connect_security_profile.ai_agent \
  -target=module.agentcore
```

`self_service_bot_alias_arn` must still be set to something well-formed for this run;
the value in the example file will do, since nothing targeted uses it.

Then, once:

- Put a value in the pepper secret (output `kba_pepper_secret_arn`): 32 random bytes,
  hex. It keys the digests of verification answers, so it is set before accounts are
  loaded and never changed without re-deriving them.
- Load the accounts table from the servicing system of record. Each item carries
  `kba_digest`, computed with `contact_tools.handlers.kba_digest`, never the answers.
- Subscribe the service that sends text messages to the topic in output
  `one_time_code_topic_arn`.

## 2. Register the gateway in Connect

In the Connect admin site, add an integration of type MCP server and select the gateway
(output `gateway_url`). Use `connect_integration_identifier` (default
`larkfield-servicing-tools`) as the integration identifier: Terraform has already put
the same value in the gateway's allowed audiences, and set the gateway's discovery URL
to `https://<alias>.my.connect.aws/.well-known/openid-configuration`. Associate the
integration with the instance.

On the security profile `larkfield-self-service-ai-agent`, grant access to the six
tools of that integration and nothing else.

## 3. Create the AI agent and the bot

`flows/ai-agent/self-service-agent.json` is the wiring, as data:

- Create an orchestration AI agent, copied from `SelfServiceOrchestrator`. Select the
  security profile above.
- Add the six MCP tools. The administrator guide lists overriding input values among
  the tool configuration options: use it to bind `contact_id` to the current contact
  on every tool, so the model never supplies it. Behind that, the tools refuse a
  contact id that has no session, and a session exists only for a contact the flow
  started.
- Replace the default return-to-control tools with `Complete` and `Escalate` using the
  input schemas and instructions in the file.
- Use `src/contact_agent/prompts/orchestration.md` as the orchestration prompt.
- Set the agent as the default self-service agent, create a conversational AI bot with
  the Connect AI agent intent enabled, and put the bot's alias ARN in
  `terraform.tfvars`.

## 4. The flow and everything else

```bash
terraform apply
```

This creates the hours, queue, routing profile, the inbound flow rendered from
`flows/inbound-self-service.json`, the Lambda association, and the two storage configs
(contact records to the Kinesis stream, chat transcripts to the data bucket). Attach
the flow to the chat widget and to a claimed phone number.

## 5. First contacts

Before real traffic, run these by hand on chat and check each in the lake
(`src/contact_agent/sql/` in the workgroup from output `athena_workgroup`):

| Contact | What to confirm |
| --- | --- |
| Ask for a balance, verify, say goodbye | `outcome = completed`, `verified = true`, one row in `contacts` and one in `conversation_stats` |
| Ask for a balance, refuse to verify | No amount in the transcript; `verification_outcome = not_attempted` |
| Three wrong answers | Routed to the queue; `escalation_reason = verification_failed`; `escalationSummary` is in the contact attributes |
| Ask for a person | Routed to the queue with a summary |
| Move a payment date twice to the same date | One change on the account (`record_version` rose by one) |
| Close the chat mid-conversation | `outcome = abandoned` |

The contact attributes the flow sets are the same ones the simulator sets, so the SQL
and the flattening function need no change. What does need tuning on real traffic is
the prompt, and the Firehose buffer if five-minute freshness is not enough.

## Differences from the local root

| Setting | Local | AWS |
| --- | --- | --- |
| Business date for payment rules | Pinned to 2026-11-02 | The current UTC date |
| Deletion protection, key deletion window | Off, 7 days | On, 30 days |
| Log retention | 7 days | 365 days |
| Firehose buffer | 5 seconds | 300 seconds |
| Stream retention | 24 hours | 168 hours |
| X-Ray tracing | PassThrough | Active |
| One-time codes | A queue the simulator reads | The lender's SMS sender |
