variable "aws_account_id" {
  description = "The only account this root may be applied to."
  type        = string

  validation {
    condition     = can(regex("^\\d{12}$", var.aws_account_id))
    error_message = "aws_account_id must be a 12-digit account id."
  }
}

variable "region" {
  description = "Region for every resource. Amazon Connect, AgentCore Gateway and the lake stay together."
  type        = string
  default     = "us-east-1"
}

variable "environment" {
  description = "Environment name, part of every resource name."
  type        = string
  default     = "prod"

  validation {
    condition     = can(regex("^[a-z0-9]{2,10}$", var.environment))
    error_message = "environment must be 2-10 lowercase letters or digits."
  }
}

variable "owner" {
  description = "Team that owns the stack, for the Owner tag."
  type        = string
  default     = "servicing-platform"
}

variable "build_dir" {
  description = "Directory holding tools.zip (`make build`)."
  type        = string
  default     = "../../../build"
}

variable "lambda_architecture" {
  description = "Architecture the functions run on."
  type        = string
  default     = "arm64"
}

variable "connect_instance_alias" {
  description = "Alias for the Connect instance. Globally unique; becomes https://<alias>.my.connect.aws."
  type        = string
}

variable "connect_integration_identifier" {
  description = "Integration identifier used when registering the gateway in Connect as an MCP server."
  type        = string
  default     = "larkfield-servicing-tools"
}

variable "self_service_bot_alias_arn" {
  description = "Alias ARN of the conversational AI bot that fronts the self-service AI agent."
  type        = string
}

variable "projection_start_date" {
  description = "First day the lake tables project partitions for (YYYY-MM-DD). Use the go-live date."
  type        = string
}
