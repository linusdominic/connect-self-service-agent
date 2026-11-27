variable "name_prefix" {
  description = "Prefix for every resource name."
  type        = string
}

variable "package_path" {
  description = "Path to tools.zip, built by scripts/build_lambdas.py."
  type        = string
}

variable "lambda_architecture" {
  description = "CPU architecture the functions run on."
  type        = string
  default     = "arm64"
}

variable "kms_key_arn" {
  description = "Key that encrypts the stream, the bucket and the query results."
  type        = string
}

variable "deletion_protection" {
  description = "Keep the bucket and workgroup from being destroyed with data in them. Off only for throwaway environments."
  type        = bool
  default     = true
}

variable "stream_retention_hours" {
  description = "How long the contact record stream keeps records, which is how far back a replay can reach."
  type        = number
  default     = 168
}

variable "buffering_interval_seconds" {
  description = "How long Firehose buffers before writing an object. Lower means fresher reports and more, smaller objects."
  type        = number
  default     = 300
}

variable "transcript_retention_days" {
  description = "How long chat transcripts are kept."
  type        = number
  default     = 730
}

variable "projection_start_date" {
  description = "First day Athena projects partitions for (YYYY-MM-DD)."
  type        = string
}

variable "athena_bytes_scanned_cutoff" {
  description = "Per-query scan limit for the workgroup, in bytes."
  type        = number
  default     = 1073741824
}

variable "log_retention_days" {
  description = "CloudWatch Logs retention."
  type        = number
  default     = 365
}

variable "tracing_mode" {
  description = "X-Ray tracing mode for the functions."
  type        = string
  default     = "Active"
}

variable "tags" {
  description = "Tags added to every resource in this module."
  type        = map(string)
  default     = {}
}
