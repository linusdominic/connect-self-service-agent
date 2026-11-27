# Read by src/contact_agent/sandbox.py from .run/outputs.json.

output "accounts_table" {
  description = "Loan accounts table name."
  value       = module.data.accounts_table.name
}

output "sessions_table" {
  description = "Contact sessions table name."
  value       = module.data.sessions_table.name
}

output "requests_table" {
  description = "Callbacks and cases table name."
  value       = module.data.requests_table.name
}

output "kba_pepper_secret_arn" {
  description = "Secret holding the verification HMAC key."
  value       = module.data.kba_pepper_secret_arn
}

output "tool_function_names" {
  description = "Tool name to Lambda function name."
  value       = module.tools.tool_function_names
}

output "session_function_name" {
  description = "Function the contact flow invokes."
  value       = module.tools.session_function_name
}

output "contact_record_stream" {
  description = "Kinesis stream contact records are written to."
  value       = module.pipeline.contact_record_stream
}

output "data_bucket" {
  description = "Bucket holding transcripts and the lake."
  value       = module.pipeline.data_bucket
}

output "records_prefix" {
  description = "Key prefix of the contacts table."
  value       = module.pipeline.records_prefix
}

output "stats_prefix" {
  description = "Key prefix of the conversation_stats table."
  value       = module.pipeline.stats_prefix
}

output "transcripts_prefix" {
  description = "Key prefix chat transcripts are stored under."
  value       = module.pipeline.transcripts_prefix
}

output "glue_database" {
  description = "Glue database."
  value       = module.pipeline.glue_database
}

output "athena_workgroup" {
  description = "Athena workgroup."
  value       = module.pipeline.athena_workgroup
}

output "handset_queue_url" {
  description = "Queue that plays the customer's phone for one-time codes."
  value       = aws_sqs_queue.handset.url
}
