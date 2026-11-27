# Emulator root: the tool layer and the contact-record pipeline, the same modules
# envs/aws composes, with short buffers and no deletion protection. Amazon Connect and
# AgentCore Gateway are not here: nothing can host them locally. The contact simulator
# and the local MCP gateway (src/contact_agent) stand in for them.

locals {
  name_prefix = "larkfield-selfservice-local"
  package     = "${var.build_dir}/tools.zip"
}

module "data" {
  source = "../../modules/data"

  name_prefix                 = local.name_prefix
  deletion_protection         = false
  kms_deletion_window_days    = 7
  secret_recovery_window_days = 0
}

module "tools" {
  source = "../../modules/tools"

  name_prefix             = local.name_prefix
  package_path            = local.package
  lambda_architecture     = var.lambda_architecture
  accounts_table          = module.data.accounts_table
  sessions_table          = module.data.sessions_table
  requests_table          = module.data.requests_table
  kms_key_arn             = module.data.kms_key_arn
  kba_pepper_secret_arn   = module.data.kba_pepper_secret_arn
  one_time_code_topic_arn = module.data.one_time_code_topic_arn
  business_date           = var.business_date
  log_retention_days      = 7
  # The emulator has no X-Ray.
  tracing_mode = "PassThrough"
}

module "pipeline" {
  source = "../../modules/pipeline"

  name_prefix                = local.name_prefix
  package_path               = local.package
  lambda_architecture        = var.lambda_architecture
  kms_key_arn                = module.data.kms_key_arn
  deletion_protection        = false
  stream_retention_hours     = 24
  buffering_interval_seconds = 5
  projection_start_date      = "2026-01-01"
  log_retention_days         = 7
  tracing_mode               = "PassThrough"
}

# The customer's phone. One-time codes published to the topic land here, and the
# contact simulator reads them the way a customer reads a text message. Exists only
# in this root.
resource "aws_sqs_queue" "handset" {
  name                      = "${local.name_prefix}-handset"
  message_retention_seconds = 3600
}

data "aws_iam_policy_document" "handset" {
  statement {
    effect    = "Allow"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.handset.arn]

    principals {
      type        = "Service"
      identifiers = ["sns.amazonaws.com"]
    }

    condition {
      test     = "ArnEquals"
      variable = "aws:SourceArn"
      values   = [module.data.one_time_code_topic_arn]
    }
  }
}

resource "aws_sqs_queue_policy" "handset" {
  queue_url = aws_sqs_queue.handset.id
  policy    = data.aws_iam_policy_document.handset.json
}

resource "aws_sns_topic_subscription" "handset" {
  topic_arn            = module.data.one_time_code_topic_arn
  protocol             = "sqs"
  endpoint             = aws_sqs_queue.handset.arn
  raw_message_delivery = true
}
