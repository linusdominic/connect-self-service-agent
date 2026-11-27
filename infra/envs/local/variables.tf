variable "emulator_endpoint" {
  description = "Endpoint of the AWS emulator. Must be loopback or the compose service name; anything else is refused."
  type        = string
  default     = "http://floci:4566"

  validation {
    condition     = can(regex("^http://(localhost|127\\.0\\.0\\.1|floci|host\\.docker\\.internal):[0-9]{2,5}$", var.emulator_endpoint))
    error_message = "emulator_endpoint must be http://localhost:<port>, http://127.0.0.1:<port>, http://floci:<port> or http://host.docker.internal:<port>. This root never talks to real AWS."
  }
}

variable "region" {
  description = "Region name the emulator reports."
  type        = string
  default     = "us-east-1"
}

variable "lambda_architecture" {
  description = "Architecture the functions run on. The emulator runs them on the Docker host's architecture."
  type        = string
}

variable "build_dir" {
  description = "Directory holding tools.zip."
  type        = string
  default     = "../../../build"
}

variable "business_date" {
  description = "Servicing business date the payment rules are evaluated against, pinned so the scenario set is reproducible."
  type        = string
  default     = "2026-11-02"
}
