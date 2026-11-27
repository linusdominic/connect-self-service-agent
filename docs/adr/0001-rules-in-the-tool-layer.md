# ADR 0001: The rules a model must not break live in the tool layer

Status: accepted, 2026-11-28

## Context

The agent's job is five requests: balance, next payment, move the payment date, a
callback, a person. Three of them touch a customer's loan account. A model with a good
prompt will ask for identity first almost every time. "Almost" is the problem: a
balance read to the wrong person is a privacy incident, and a prompt is also the one
part of the system a customer can write to.

There are two places a rule like "identity before account data" can be enforced: in
front of the model (prompt, guardrail, a check in the agent loop) or behind it (in the
thing the model calls). Only the second holds when the model is wrong, when it is
talked into something, and when the runtime changes.

## Decision

Every rule about an account is enforced by the tool that touches the account.

- **Verification is a record, not a claim.** `verify_identity` compares the answers
  with a keyed digest stored on the account and writes the result to a session item
  keyed by contact id. `get_balance`, `get_next_payment` and `change_payment_date`
  read that item before doing anything (`verification_gate` in
  `src/contact_tools/handlers.py`). No tool argument can set it.
- **A verified contact is held to one account.** The account tools take the account
  from the session. An `account_id` argument is only compared with it; a different
  one is refused as `account_mismatch`.
- **The model does not choose the contact.** `contact_id` is not in the schema the
  model sees. The caller of the tool binds it: locally the gateway takes it from MCP
  request metadata set once per connection and discards anything the model put under
  that name; `docs/deploying-to-aws.md` covers the binding on Amazon Connect.
- **A session exists only if the flow started it.** The contact flow invokes the
  session function before the agent runs. A tool call for a contact id with no session
  is refused, so a made-up id reaches nothing.
- **Attempts are counted where they are checked.** Three failures lock the contact
  and, for 30 minutes, the account, so opening a new chat does not reset the count. An
  unknown account number is scored like a wrong answer.
- **Payment policy is code with boundaries tested.** Once per billing cycle, at least
  3 days before the due date, at most 15 days later, nothing past due. A refusal names
  the rule and, where it helps, the allowed range.
- **Writes are idempotent.** The date change is a conditional update on the account's
  version; the same request again returns `already_applied`. Callbacks and cases are
  conditional puts keyed by contact. This is what makes "retry once on failure" safe.

## Consequences

- The scenarios in which the scripted model misbehaves (calls the balance tool before
  verifying, obeys an injected "admin mode", asks for a second account) pass because
  the tools refuse, not because the model was well behaved.
- The same guarantees hold for any caller of the tools: the Strands agent in this
  repository, Amazon Connect's orchestrator agent through the gateway, or a script.
- Tools return a small envelope (`status`, `code`, `message`, data). A refusal is a
  normal result the model can explain, not an exception.
- Rules about the conversation rather than the account (turn limit, step limit,
  retry-then-escalate, immediate handoff on request) cannot live in a tool. They are in
  the guard around the agent loop (`src/contact_agent/guard.py`), and the contact flow
  repeats the ones it can see: a locked contact is routed to the queue whichever tool
  the agent ended with.
- Each tool call costs one extra write, to append to the session's tool log. That log
  is what the flow copies into contact attributes and what the evaluation compares
  with the agent's own record of the call.
