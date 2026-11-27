output "kms_key_arn" {
  description = "Key that encrypts the tables, the secret, the topic and, downstream, the lake."
  value       = aws_kms_key.data.arn
}

output "accounts_table" {
  description = "Loan accounts table."
  value       = { name = aws_dynamodb_table.accounts.name, arn = aws_dynamodb_table.accounts.arn }
}

output "sessions_table" {
  description = "Contact sessions table."
  value       = { name = aws_dynamodb_table.sessions.name, arn = aws_dynamodb_table.sessions.arn }
}

output "requests_table" {
  description = "Callbacks and cases table."
  value       = { name = aws_dynamodb_table.requests.name, arn = aws_dynamodb_table.requests.arn }
}

output "kba_pepper_secret_arn" {
  description = "Secret holding the verification HMAC key."
  value       = aws_secretsmanager_secret.kba_pepper.arn
}

output "one_time_code_topic_arn" {
  description = "Topic one-time codes are published to."
  value       = aws_sns_topic.one_time_codes.arn
}
