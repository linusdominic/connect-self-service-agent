# Production root: the tool layer and the contact-record pipeline (the same three
# modules the local root applies to the emulator), plus the two that only exist on AWS:
# the AgentCore gateway in front of the tools and the Amazon Connect configuration.
#
# Everything not set here uses the modules' defaults, which are the production values:
# deletion protection on, 365-day logs, X-Ray tracing, 7 days of stream retention,
# 5-minute Firehose buffers, and the real calendar as the business date.

locals {
  name_prefix = "larkfield-selfservice-${var.environment}"
  package     = "${var.build_dir}/tools.zip"
}

module "data" {
  source = "../../modules/data"

  name_prefix = local.name_prefix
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
}

module "pipeline" {
  source = "../../modules/pipeline"

  name_prefix           = local.name_prefix
  package_path          = local.package
  lambda_architecture   = var.lambda_architecture
  kms_key_arn           = module.data.kms_key_arn
  projection_start_date = var.projection_start_date
}

module "connect" {
  source = "../../modules/connect"

  instance_alias             = var.connect_instance_alias
  flows_dir                  = "${path.module}/../../../flows"
  session_function_arn       = module.tools.session_function_arn
  self_service_bot_alias_arn = var.self_service_bot_alias_arn
  contact_record_stream_arn  = module.pipeline.contact_record_stream_arn
  data_bucket                = module.pipeline.data_bucket
  transcripts_prefix         = module.pipeline.transcripts_prefix
  kms_key_arn                = module.data.kms_key_arn
}

module "agentcore" {
  source = "../../modules/agentcore"

  name_prefix                    = local.name_prefix
  tool_function_arns             = module.tools.tool_function_arns
  tool_schemas_file              = "${path.module}/../../tool_schemas.json"
  connect_access_url             = module.connect.access_url
  connect_integration_identifier = var.connect_integration_identifier
  kms_key_arn                    = module.data.kms_key_arn
}
