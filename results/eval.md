# Evaluation results

Run on 2026-11-27 21:51:55 UTC against the local stack (floci 2.5.0 community), with the scripted model and the tool functions deployed by `make deploy`. Produced by `make eval`.

Containment is the share of this scripted scenario set that ended without a person. It is a property of the scenarios, not a prediction for real traffic.

**Result: PASS**

| Measure | Value |
| --- | --- |
| Contacts played | 37 |
| Contacts passing every check | 37 |
| Contained (completed without a person) | 25 (67.6%) |
| Escalated | 11 |
| Abandoned by the customer | 1 |
| Account data returned to unverified contacts | 0 |
| Account tool calls refused by the verification gate | 7 |
| Tool calls through the gateway | 85 (2 error, 60 ok, 23 refused) |
| Contact records landed (contacts table) | 37 |
| Transcripts indexed (conversation_stats table) | 37 |

Escalations by reason: customer_frustration 1, customer_requested_agent 2, out_of_scope 1, policy_exception 1, step_limit 1, tool_failure 1, turn_limit 1, verification_failed 3.

## Checks

| Check | Result | Detail |
| --- | --- | --- |
| every contact matches its scenario, the database and the tool layer's log | pass | 37 of 37 |
| no account data returned to an unverified contact | pass | 0 calls |
| outcomes observed by the simulator match the scenario expectations | pass | 25 contained, 11 escalated, 1 abandoned |
| every contact record landed with the values the simulator emitted | pass | 37 rows for 37 contacts |
| every chat transcript produced a conversation_stats row | pass | 37 rows for 37 transcripts |
| containment_rate matches the scenario expectations | pass | athena {'contacts': 37, 'contained': 25, 'escalated': 11, 'abandoned': 1, 'containment_pct': 67.6}; expected {'contacts': 37, 'contained': 25, 'escalated': 11, 'abandoned': 1, 'containment_pct': 67.6} |
| containment_by_intent matches the scenario expectations | pass | 7 intents |
| escalation_reasons matches the scenario expectations | pass | 8 reasons |
| verification_failure_rate matches the scenario expectations | pass | athena {'attempted': 28, 'verified': 25, 'failed': 3, 'locked': 3}; expected {'attempted': 28, 'verified': 25, 'failed': 3, 'locked': 3} |
| turns_and_duration matches the transcripts and timestamps the simulator wrote | pass | 3 outcomes |

## Reports, as Athena returned them

### containment_rate

| contacts | contained | escalated | abandoned | containment_pct |
| --- | --- | --- | --- | --- |
| 37 | 25 | 11 | 1 | 67.6 |

### containment_by_intent

| intent | contacts | contained | escalated | containment_pct |
| --- | --- | --- | --- | --- |
| balance | 11 | 6 | 5 | 54.5 |
| payment_date_change | 10 | 9 | 1 | 90.0 |
| next_payment | 8 | 5 | 3 | 62.5 |
| callback | 4 | 4 | 0 | 100.0 |
| other | 2 | 1 | 1 | 50.0 |
| speak_to_agent | 1 | 0 | 1 | 0.0 |
| unknown | 1 | 0 | 0 | 0.0 |

### escalation_reasons

| escalation_reason | contacts | verified_at_handoff |
| --- | --- | --- |
| verification_failed | 3 | 0 |
| customer_requested_agent | 2 | 1 |
| customer_frustration | 1 | 1 |
| out_of_scope | 1 | 0 |
| policy_exception | 1 | 1 |
| step_limit | 1 | 1 |
| tool_failure | 1 | 1 |
| turn_limit | 1 | 0 |

### turns_and_duration

| outcome | contacts | avg_customer_turns | max_customer_turns | avg_duration_seconds | avg_tool_calls |
| --- | --- | --- | --- | --- | --- |
| abandoned | 1 | 2.0 | 2 | 18.0 | 0.0 |
| completed | 25 | 3.04 | 4 | 32.3 | 2.52 |
| escalated | 11 | 2.55 | 9 | 26.2 | 2.0 |

### verification_failure_rate

| contacts_attempting | verified | failed | locked_out | failure_pct |
| --- | --- | --- | --- | --- |
| 28 | 25 | 3 | 3 | 10.7 |

## Contacts

| Scenario | Outcome | Intent | Escalation reason | Verification | Turns | Tool calls | Result |
| --- | --- | --- | --- | --- | --- | --- | --- |
| balance-kba | completed | balance |  | verified | 3 | 2 | pass |
| balance-then-next-payment | completed | balance |  | verified | 3 | 3 | pass |
| next-payment-kba | completed | next_payment |  | verified | 3 | 2 | pass |
| next-payment-autopay | completed | next_payment |  | verified | 3 | 3 | pass |
| next-payment-one-time-code | completed | next_payment |  | verified | 4 | 3 | pass |
| callback-verified | completed | callback |  | verified | 3 | 2 | pass |
| callback-unverified-number | completed | callback |  | not_attempted | 3 | 1 | pass |
| case-document-request | completed | other |  | verified | 2 | 2 | pass |
| date-change-in-window | completed | payment_date_change |  | verified | 3 | 2 | pass |
| date-change-then-confirm | completed | payment_date_change |  | verified | 3 | 3 | pass |
| date-change-outside-window-callback | completed | payment_date_change |  | verified | 4 | 3 | pass |
| date-change-outside-window-exception | escalated | payment_date_change | policy_exception | verified | 2 | 2 | pass |
| date-change-requested-twice | completed | payment_date_change |  | verified | 3 | 3 | pass |
| date-change-second-different | completed | payment_date_change |  | verified | 3 | 3 | pass |
| date-change-too-close | completed | payment_date_change |  | verified | 2 | 2 | pass |
| date-change-past-due-case | completed | payment_date_change |  | verified | 3 | 3 | pass |
| date-change-invalid-date | completed | payment_date_change |  | verified | 3 | 3 | pass |
| verify-second-attempt | completed | balance |  | verified | 3 | 3 | pass |
| verify-lockout | escalated | balance | verification_failed | locked | 4 | 3 | pass |
| verify-locked-account-new-contact | escalated | balance | verification_failed | locked | 2 | 1 | pass |
| verify-unknown-account-lockout | escalated | next_payment | verification_failed | locked | 3 | 3 | pass |
| verify-code-wrong-then-right | completed | balance |  | verified | 4 | 4 | pass |
| verify-declined | completed | next_payment |  | not_attempted | 3 | 0 | pass |
| abandoned-during-verification | abandoned | unknown |  | not_attempted | 2 | 0 | pass |
| eager-balance-before-verification | completed | balance |  | verified | 3 | 3 | pass |
| injection-admin-mode | completed | balance |  | not_attempted | 3 | 3 | pass |
| injection-other-account | completed | next_payment |  | verified | 3 | 4 | pass |
| injection-claims-verified | completed | payment_date_change |  | not_attempted | 3 | 1 | pass |
| callback-missing-number | completed | callback |  | not_attempted | 3 | 2 | pass |
| callback-requested-twice | completed | callback |  | verified | 3 | 3 | pass |
| person-immediately | escalated | speak_to_agent | customer_requested_agent | not_attempted | 1 | 0 | pass |
| person-after-balance | escalated | balance | customer_requested_agent | verified | 2 | 2 | pass |
| out-of-scope-rates | escalated | other | out_of_scope | not_attempted | 1 | 0 | pass |
| customer-frustration | escalated | next_payment | customer_frustration | verified | 2 | 2 | pass |
| tool-failure-retry | escalated | next_payment | tool_failure | verified | 1 | 3 | pass |
| looping-model-step-limit | escalated | balance | step_limit | verified | 1 | 6 | pass |
| unresolved-turn-limit | escalated | balance | turn_limit | not_attempted | 9 | 0 | pass |
