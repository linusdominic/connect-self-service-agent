variable "name_prefix" {
  description = "Prefix for every resource name."
  type        = string
}

variable "package_path" {
  description = "Path to tools.zip, built by scripts/build_lambdas.py."
  type        = string
}

variable "lambda_architecture" {
  description = "CPU architecture the functions run on. The package is pure Python, so either works."
  type        = string
  default     = "arm64"
}

variable "accounts_table" {
  description = "Loan accounts table."
  type        = object({ name = string, arn = string })
}

variable "sessions_table" {
  description = "Contact sessions table."
  type        = object({ name = string, arn = string })
}

variable "requests_table" {
  description = "Callbacks and cases table."
  type        = object({ name = string, arn = string })
}

variable "kms_key_arn" {
  description = "Key that encrypts the tables, the secret and the topic."
  type        = string
}

variable "kba_pepper_secret_arn" {
  description = "Secret holding the verification HMAC key. Only verify_identity may read it."
  type        = string
}

variable "one_time_code_topic_arn" {
  description = "Topic one-time codes are published to. Only verify_identity may publish."
  type        = string
}

variable "business_date" {
  description = "Pin the servicing business date (YYYY-MM-DD) that payment rules are evaluated against. null uses the current UTC date."
  type        = string
  default     = null

  validation {
    condition     = var.business_date == null || can(regex("^\\d{4}-\\d{2}-\\d{2}$", var.business_date))
    error_message = "business_date must be YYYY-MM-DD or null."
  }
}

variable "log_retention_days" {
  description = "CloudWatch Logs retention for every function."
  type        = number
  default     = 365
}

variable "tracing_mode" {
  description = "X-Ray tracing mode for every function."
  type        = string
  default     = "Active"
}

variable "tags" {
  description = "Tags added to every resource in this module."
  type        = map(string)
  default     = {}
}
