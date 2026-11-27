# The Amazon Connect side: instance, hours, the escalation queue and its routing
# profile, the inbound flow, the Lambda function the flow may invoke, where contact
# records and chat transcripts go, and the security profile the AI agent runs under.
#
# Three things are created in the Connect admin site rather than here, because the AWS
# provider has no resource for them: the orchestrator AI agent itself (its tool wiring
# is in flows/ai-agent/self-service-agent.json), the conversational AI bot that fronts
# it (its alias ARN comes in as a variable), and the registration of the AgentCore
# gateway as an MCP server integration. docs/deploying-to-aws.md has the order.

resource "aws_connect_instance" "this" {
  instance_alias            = var.instance_alias
  identity_management_type  = "CONNECT_MANAGED"
  inbound_calls_enabled     = true
  outbound_calls_enabled    = false
  contact_flow_logs_enabled = true
  tags                      = var.tags
}

resource "aws_connect_hours_of_operation" "servicing" {
  instance_id = aws_connect_instance.this.id
  name        = "servicing-hours"
  description = "When servicing specialists take escalated contacts"
  time_zone   = var.time_zone

  dynamic "config" {
    for_each = var.servicing_hours

    content {
      day = config.key

      start_time {
        hours   = config.value.open_hour
        minutes = 0
      }

      end_time {
        hours   = config.value.close_hour
        minutes = 0
      }
    }
  }

  tags = var.tags
}

resource "aws_connect_queue" "escalations" {
  instance_id           = aws_connect_instance.this.id
  name                  = var.escalation_queue_name
  description           = "Contacts the self-service agent handed to a person, with the handoff summary in contact attributes"
  hours_of_operation_id = aws_connect_hours_of_operation.servicing.hours_of_operation_id
  tags                  = var.tags
}

resource "aws_connect_routing_profile" "specialists" {
  instance_id               = aws_connect_instance.this.id
  name                      = "servicing-specialists"
  description               = "Specialists who take escalated self-service contacts on voice and chat"
  default_outbound_queue_id = aws_connect_queue.escalations.queue_id

  media_concurrencies {
    channel     = "VOICE"
    concurrency = 1
  }

  media_concurrencies {
    channel     = "CHAT"
    concurrency = 3
  }

  queue_configs {
    channel  = "VOICE"
    delay    = 0
    priority = 1
    queue_id = aws_connect_queue.escalations.queue_id
  }

  queue_configs {
    channel  = "CHAT"
    delay    = 0
    priority = 1
    queue_id = aws_connect_queue.escalations.queue_id
  }

  tags = var.tags
}

# --- the inbound flow ---------------------------------------------------------------

# Every ${placeholder} in a flow file must be supplied here, and every function ARN
# supplied here must be associated with the instance below. tests/unit/test_flows.py
# checks both.
resource "aws_connect_contact_flow" "inbound" {
  instance_id = aws_connect_instance.this.id
  name        = "larkfield-inbound-self-service"
  description = "Hands chat and voice contacts to the self-service AI agent and routes escalations to the servicing queue"
  type        = "CONTACT_FLOW"

  content = templatefile("${var.flows_dir}/inbound-self-service.json", {
    session_function_arn       = var.session_function_arn
    self_service_bot_alias_arn = var.self_service_bot_alias_arn
    escalation_queue_arn       = aws_connect_queue.escalations.arn
  })

  tags = var.tags

  depends_on = [aws_connect_lambda_function_association.session]
}

resource "aws_connect_lambda_function_association" "session" {
  instance_id  = aws_connect_instance.this.id
  function_arn = var.session_function_arn
}

resource "aws_lambda_permission" "session" {
  statement_id  = "AllowConnectInstance"
  action        = "lambda:InvokeFunction"
  function_name = var.session_function_arn
  principal     = "connect.amazonaws.com"
  source_arn    = aws_connect_instance.this.arn
}

# --- where the contact data goes ----------------------------------------------------

resource "aws_connect_instance_storage_config" "contact_records" {
  instance_id   = aws_connect_instance.this.id
  resource_type = "CONTACT_TRACE_RECORDS"

  storage_config {
    storage_type = "KINESIS_STREAM"

    kinesis_stream_config {
      stream_arn = var.contact_record_stream_arn
    }
  }
}

resource "aws_connect_instance_storage_config" "chat_transcripts" {
  instance_id   = aws_connect_instance.this.id
  resource_type = "CHAT_TRANSCRIPTS"

  storage_config {
    storage_type = "S3"

    s3_config {
      bucket_name   = var.data_bucket
      bucket_prefix = "${trimsuffix(var.transcripts_prefix, "/")}/${var.instance_alias}/ChatTranscripts"

      encryption_config {
        encryption_type = "KMS"
        key_id          = var.kms_key_arn
      }
    }
  }
}

# --- what the AI agent may do -------------------------------------------------------

# AI agents run under a security profile, like users. This one starts with no
# permissions. Access to the six gateway tools is granted on it in the admin site once
# the gateway is registered as an integration (the permission names are derived from
# that registration); var.ai_agent_permissions is for anything else it needs.
resource "aws_connect_security_profile" "ai_agent" {
  instance_id = aws_connect_instance.this.id
  name        = "larkfield-self-service-ai-agent"
  description = "Self-service AI agent: the six servicing tools on the AgentCore gateway and nothing else"
  permissions = var.ai_agent_permissions
  tags        = var.tags
}
