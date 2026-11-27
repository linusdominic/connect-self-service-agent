# ADR 0004: Contact records through a stream into an S3 lake, queried with Athena

Status: accepted, 2026-11-28

## Context

"Does it actually resolve requests" is a question about every contact, not about a
test set. Amazon Connect emits a contact record per contact and stores a chat
transcript per chat. Those two are the system of record for containment, escalation
reasons and conversation length, and for picking contacts to review.

## Decision

- **Contact records go to a Kinesis data stream** (Connect's instance storage config),
  and a Firehose delivery stream reads it. A transformation function
  (`flatten_contact_record`) turns each record into one flat row: outcome, intent,
  verified, verification outcome and attempts, escalation reason, tool-call counts,
  duration, queue. Rows land as gzipped JSON lines under `contact_records/dt=.../`.
- **Transcripts stay objects.** An S3 notification invokes a function that counts
  customer turns and agent messages and writes one row per transcript to a second
  delivery stream, `conversation_stats/dt=.../`. Message text is never copied into a
  table.
- **Glue tables with partition projection, an Athena workgroup, five named queries**
  in `src/contact_agent/sql/`: containment rate, containment by intent, escalation
  reasons, turns and duration, verification failure rate.
- **At-least-once is handled in SQL.** Every query first keeps the row with the
  highest `updated_epoch` per contact.
- **The facts come from the tool layer.** `verified`, attempt and tool-call counts are
  copied into contact attributes by the flow from the session function's summary. The
  outcome comes from which return-to-control tool ended the conversation. A contact
  whose customer leaves mid-conversation keeps the one attribute set before the agent
  started: `outcome = abandoned`.

## What was measured on the emulator before choosing

Floci 2.5.0 on this machine, with a ten-line script per behaviour:

| Behaviour | Observation |
| --- | --- |
| Kinesis Data Streams: create, put, get | Worked |
| Lambda event source mapping on a stream | Worked; 7 of 7 records delivered |
| Firehose with a Kinesis stream as source | Worked. Delivered only records put after the delivery stream existed |
| Firehose Lambda transformation | Worked |
| Firehose record delimiter | The emulator writes a newline between records; rows here carry their own, which is also what Firehose on AWS needs |
| `!{timestamp:yyyy-MM-dd}` in the S3 prefix | Evaluated, in UTC |
| S3 notification to Lambda with a prefix filter | Worked |
| Athena over gzipped JSON with a window function, a join and aggregates | Worked |
| Athena engine container | Started with a fixed container name, so two stacks on one Docker host collide. This stack runs the engine as its own compose service and points the emulator at it (`FLOCI_SERVICES_DUCK_URL`) |

## Consequences

- JSON lines keep the transformation a pure function and the files readable. At
  contact-centre volumes that is enough; the next step when it is not is Firehose
  record-format conversion to Parquet against the same Glue schema.
- The emulator's Athena is DuckDB and infers column types from the files, so the SQL
  uses only constructs that mean the same in both engines (a unit test rejects the
  Trino-only functions that would not), and durations are computed in the
  transformation function rather than with timestamp functions in SQL.
- The emulator fails every query when a table has no objects. `make report` and the
  evaluation check that both prefixes have data before running SQL, which on AWS also
  avoids scanning nothing.
- Reports are as fresh as the Firehose buffer: 5 minutes by default, 5 seconds on the
  local stack.
- The stream keeps 7 days by default, which is how far back a second consumer or a
  replay can reach.
