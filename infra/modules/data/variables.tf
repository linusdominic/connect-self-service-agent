variable "name_prefix" {
  description = "Prefix for every resource name, for example larkfield-selfservice-prod."
  type        = string
}

variable "deletion_protection" {
  description = "Protect the tables from deletion. Off only for throwaway environments."
  type        = bool
  default     = true
}

variable "kms_deletion_window_days" {
  description = "Waiting period before a scheduled key deletion."
  type        = number
  default     = 30
}

variable "secret_recovery_window_days" {
  description = "Recovery window for the pepper secret. 0 deletes immediately."
  type        = number
  default     = 30
}

variable "tags" {
  description = "Tags added to every resource in this module."
  type        = map(string)
  default     = {}
}
