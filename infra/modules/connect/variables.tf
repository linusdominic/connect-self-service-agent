variable "instance_alias" {
  description = "Alias of the Connect instance. Also the host name of its access URL."
  type        = string
}

variable "time_zone" {
  description = "Time zone of the servicing hours."
  type        = string
  default     = "America/New_York"
}

variable "servicing_hours" {
  description = "Day to opening and closing hour (24-hour clock) for the escalation queue."
  type        = map(object({ open_hour = number, close_hour = number }))
  default = {
    MONDAY    = { open_hour = 8, close_hour = 20 }
    TUESDAY   = { open_hour = 8, close_hour = 20 }
    WEDNESDAY = { open_hour = 8, close_hour = 20 }
    THURSDAY  = { open_hour = 8, close_hour = 20 }
    FRIDAY    = { open_hour = 8, close_hour = 20 }
    SATURDAY  = { open_hour = 9, close_hour = 17 }
  }
}

variable "escalation_queue_name" {
  description = "Queue that receives escalated contacts. Appears in contact records as Queue.Name."
  type        = string
  default     = "servicing-escalations"
}

variable "flows_dir" {
  description = "Directory holding the flow JSON files."
  type        = string
}

variable "session_function_arn" {
  description = "Lambda function the flow invokes to start and summarise a contact's session."
  type        = string
}

variable "self_service_bot_alias_arn" {
  description = "Alias ARN of the conversational AI bot that fronts the self-service AI agent. Created in the Connect admin site."
  type        = string

  validation {
    condition     = can(regex("^arn:aws[a-z-]*:lex:[a-z0-9-]+:\\d{12}:bot-alias/[A-Z0-9]+/[A-Z0-9]+$", var.self_service_bot_alias_arn))
    error_message = "self_service_bot_alias_arn must be a Lex V2 bot alias ARN."
  }
}

variable "contact_record_stream_arn" {
  description = "Kinesis stream contact records are written to."
  type        = string
}

variable "data_bucket" {
  description = "Bucket chat transcripts are stored in."
  type        = string
}

variable "transcripts_prefix" {
  description = "Key prefix chat transcripts are stored under. The transcript-statistics function is notified for this prefix."
  type        = string
}

variable "kms_key_arn" {
  description = "Key that encrypts stored transcripts."
  type        = string
}

variable "ai_agent_permissions" {
  description = "Security profile permissions for the AI agent, beyond the gateway tools granted in the admin site."
  type        = set(string)
  default     = []
}

variable "tags" {
  description = "Tags added to every resource in this module."
  type        = map(string)
  default     = {}
}
