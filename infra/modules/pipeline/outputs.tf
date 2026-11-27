output "data_bucket" {
  description = "Bucket holding transcripts, contact record rows, conversation statistics and query results."
  value       = aws_s3_bucket.data.bucket
}

output "data_bucket_arn" {
  description = "ARN of the data bucket."
  value       = aws_s3_bucket.data.arn
}

output "contact_record_stream" {
  description = "Name of the Kinesis stream contact records are written to."
  value       = aws_kinesis_stream.contact_records.name
}

output "contact_record_stream_arn" {
  description = "ARN of the contact record stream. Connect's instance storage config points here."
  value       = aws_kinesis_stream.contact_records.arn
}

output "transcripts_prefix" {
  description = "Key prefix chat transcripts are stored under."
  value       = local.transcripts_prefix
}

output "records_prefix" {
  description = "Key prefix of the contacts table."
  value       = local.records_prefix
}

output "stats_prefix" {
  description = "Key prefix of the conversation_stats table."
  value       = local.stats_prefix
}

output "glue_database" {
  description = "Glue database holding the contacts and conversation_stats tables."
  value       = aws_glue_catalog_database.contacts.name
}

output "athena_workgroup" {
  description = "Athena workgroup the reports run in."
  value       = aws_athena_workgroup.contacts.name
}
