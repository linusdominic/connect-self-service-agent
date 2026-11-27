# Where contacts go to be measured.
#
#   contact records   Connect -> Kinesis stream -> Firehose (Lambda flattens each record
#                     to one row) -> S3 contact_records/ -> Glue table -> Athena
#   chat transcripts  Connect -> S3 connect/.../ChatTranscripts/ -> S3 notification ->
#                     Lambda (counts turns) -> Firehose -> S3 conversation_stats/ -> Glue
#
# Message text stays in the transcript objects. The two tables hold outcomes and counts.

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  region     = data.aws_region.current.region

  bucket_name        = "${var.name_prefix}-contact-data-${local.account_id}"
  records_prefix     = "contact_records/"
  stats_prefix       = "conversation_stats/"
  transcripts_prefix = "connect/"
  database_name      = replace("${var.name_prefix}_contacts", "-", "_")
}

# --- bucket -----------------------------------------------------------------------

resource "aws_s3_bucket" "data" {
  bucket        = local.bucket_name
  force_destroy = !var.deletion_protection
  tags          = merge(var.tags, { DataClass = "contact-data" })
}

resource "aws_s3_bucket_public_access_block" "data" {
  bucket                  = aws_s3_bucket.data.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "data" {
  bucket = aws_s3_bucket.data.id

  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_versioning" "data" {
  bucket = aws_s3_bucket.data.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "data" {
  bucket = aws_s3_bucket.data.id

  rule {
    bucket_key_enabled = true

    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = var.kms_key_arn
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "data" {
  bucket = aws_s3_bucket.data.id

  rule {
    id     = "transcripts"
    status = "Enabled"

    filter {
      prefix = local.transcripts_prefix
    }

    transition {
      days          = 90
      storage_class = "STANDARD_IA"
    }

    expiration {
      days = var.transcript_retention_days
    }

    noncurrent_version_expiration {
      noncurrent_days = 30
    }
  }

  rule {
    id     = "athena-results"
    status = "Enabled"

    filter {
      prefix = "athena-results/"
    }

    expiration {
      days = 7
    }
  }

  rule {
    id     = "abort-incomplete-uploads"
    status = "Enabled"

    filter {}

    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }
}

data "aws_iam_policy_document" "bucket" {
  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.data.arn, "${aws_s3_bucket.data.arn}/*"]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "data" {
  bucket = aws_s3_bucket.data.id
  policy = data.aws_iam_policy_document.bucket.json

  depends_on = [aws_s3_bucket_public_access_block.data]
}

# --- contact records: stream -> Firehose -> S3 --------------------------------------

resource "aws_kinesis_stream" "contact_records" {
  name             = "${var.name_prefix}-contact-records"
  retention_period = var.stream_retention_hours
  encryption_type  = "KMS"
  kms_key_id       = var.kms_key_arn

  stream_mode_details {
    stream_mode = "ON_DEMAND"
  }

  tags = var.tags
}

data "aws_iam_policy_document" "transformer" {
  # A Firehose transformation function is handed its records and returns them. It
  # calls nothing, so beyond logging its role allows nothing.
  statement {
    sid       = "NoServiceAccess"
    effect    = "Deny"
    actions   = ["dynamodb:*", "s3:*", "kinesis:*", "firehose:*"]
    resources = ["*"]
  }
}

module "transformer" {
  source = "../lambda_function"

  name               = "${var.name_prefix}-record-transformer"
  description        = "Firehose transformation: one Connect contact record in, one flat analytics row out"
  handler            = "contact_tools.lambda_entry.transform_handler"
  package_path       = var.package_path
  architecture       = var.lambda_architecture
  timeout_seconds    = 60
  policy_json        = data.aws_iam_policy_document.transformer.json
  kms_key_arn        = var.kms_key_arn
  log_retention_days = var.log_retention_days
  tracing_mode       = var.tracing_mode
  tags               = var.tags
}

data "aws_iam_policy_document" "firehose_assume" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["firehose.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "sts:ExternalId"
      values   = [local.account_id]
    }
  }
}

resource "aws_iam_role" "firehose" {
  name               = "${var.name_prefix}-firehose"
  description        = "Delivers contact records and conversation statistics to the lake"
  assume_role_policy = data.aws_iam_policy_document.firehose_assume.json
  tags               = var.tags
}

data "aws_iam_policy_document" "firehose" {
  statement {
    sid       = "ReadContactRecordStream"
    effect    = "Allow"
    actions   = ["kinesis:DescribeStream", "kinesis:GetShardIterator", "kinesis:GetRecords", "kinesis:ListShards"]
    resources = [aws_kinesis_stream.contact_records.arn]
  }

  statement {
    sid       = "TransformRecords"
    effect    = "Allow"
    actions   = ["lambda:InvokeFunction", "lambda:GetFunctionConfiguration"]
    resources = [module.transformer.function_arn, "${module.transformer.function_arn}:*"]
  }

  statement {
    sid       = "WriteToLake"
    effect    = "Allow"
    actions   = ["s3:AbortMultipartUpload", "s3:GetBucketLocation", "s3:ListBucket", "s3:ListBucketMultipartUploads", "s3:PutObject"]
    resources = [aws_s3_bucket.data.arn, "${aws_s3_bucket.data.arn}/*"]
  }

  statement {
    sid       = "UseDataKey"
    effect    = "Allow"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
    resources = [var.kms_key_arn]

    condition {
      test     = "StringLike"
      variable = "kms:ViaService"
      values   = ["s3.${local.region}.amazonaws.com", "kinesis.${local.region}.amazonaws.com"]
    }
  }

  statement {
    sid       = "WriteDeliveryLogs"
    effect    = "Allow"
    actions   = ["logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.firehose.arn}:*"]
  }
}

resource "aws_iam_role_policy" "firehose" {
  name   = "delivery"
  role   = aws_iam_role.firehose.id
  policy = data.aws_iam_policy_document.firehose.json
}

resource "aws_cloudwatch_log_group" "firehose" {
  name              = "/aws/kinesisfirehose/${var.name_prefix}"
  retention_in_days = var.log_retention_days
  kms_key_id        = var.kms_key_arn
  tags              = var.tags
}

resource "aws_cloudwatch_log_stream" "firehose" {
  for_each = toset(["contact-records", "conversation-stats"])

  name           = each.key
  log_group_name = aws_cloudwatch_log_group.firehose.name
}

resource "aws_kinesis_firehose_delivery_stream" "contact_records" {
  name        = "${var.name_prefix}-contact-records"
  destination = "extended_s3"

  kinesis_source_configuration {
    kinesis_stream_arn = aws_kinesis_stream.contact_records.arn
    role_arn           = aws_iam_role.firehose.arn
  }

  extended_s3_configuration {
    role_arn            = aws_iam_role.firehose.arn
    bucket_arn          = aws_s3_bucket.data.arn
    prefix              = "${local.records_prefix}dt=!{timestamp:yyyy-MM-dd}/"
    error_output_prefix = "errors/contact_records/!{firehose:error-output-type}/dt=!{timestamp:yyyy-MM-dd}/"
    buffering_interval  = var.buffering_interval_seconds
    buffering_size      = 5
    compression_format  = "GZIP"
    kms_key_arn         = var.kms_key_arn

    processing_configuration {
      enabled = true

      processors {
        type = "Lambda"

        parameters {
          parameter_name  = "LambdaArn"
          parameter_value = "${module.transformer.function_arn}:$LATEST"
        }
      }
    }

    cloudwatch_logging_options {
      enabled         = true
      log_group_name  = aws_cloudwatch_log_group.firehose.name
      log_stream_name = aws_cloudwatch_log_stream.firehose["contact-records"].name
    }
  }

  tags = var.tags

  depends_on = [aws_iam_role_policy.firehose]
}

# --- chat transcripts: S3 -> Lambda -> Firehose -> S3 -------------------------------

resource "aws_kinesis_firehose_delivery_stream" "conversation_stats" {
  name        = "${var.name_prefix}-conversation-stats"
  destination = "extended_s3"

  server_side_encryption {
    enabled  = true
    key_type = "CUSTOMER_MANAGED_CMK"
    key_arn  = var.kms_key_arn
  }

  extended_s3_configuration {
    role_arn            = aws_iam_role.firehose.arn
    bucket_arn          = aws_s3_bucket.data.arn
    prefix              = "${local.stats_prefix}dt=!{timestamp:yyyy-MM-dd}/"
    error_output_prefix = "errors/conversation_stats/!{firehose:error-output-type}/dt=!{timestamp:yyyy-MM-dd}/"
    buffering_interval  = var.buffering_interval_seconds
    buffering_size      = 5
    compression_format  = "GZIP"
    kms_key_arn         = var.kms_key_arn

    cloudwatch_logging_options {
      enabled         = true
      log_group_name  = aws_cloudwatch_log_group.firehose.name
      log_stream_name = aws_cloudwatch_log_stream.firehose["conversation-stats"].name
    }
  }

  tags = var.tags

  depends_on = [aws_iam_role_policy.firehose]
}

data "aws_iam_policy_document" "transcript_stats" {
  statement {
    sid       = "ReadTranscripts"
    effect    = "Allow"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.data.arn}/${local.transcripts_prefix}*"]
  }

  statement {
    sid       = "WriteStatistics"
    effect    = "Allow"
    actions   = ["firehose:PutRecord"]
    resources = [aws_kinesis_firehose_delivery_stream.conversation_stats.arn]
  }

  statement {
    sid       = "DecryptTranscripts"
    effect    = "Allow"
    actions   = ["kms:Decrypt"]
    resources = [var.kms_key_arn]

    condition {
      test     = "StringLike"
      variable = "kms:ViaService"
      values   = ["s3.${local.region}.amazonaws.com"]
    }
  }
}

module "transcript_stats" {
  source = "../lambda_function"

  name               = "${var.name_prefix}-transcript-stats"
  description        = "Counts customer turns in each new chat transcript and writes one statistics row"
  handler            = "contact_tools.lambda_entry.transcript_handler"
  package_path       = var.package_path
  architecture       = var.lambda_architecture
  timeout_seconds    = 30
  environment        = { STATS_DELIVERY_STREAM = aws_kinesis_firehose_delivery_stream.conversation_stats.name }
  policy_json        = data.aws_iam_policy_document.transcript_stats.json
  kms_key_arn        = var.kms_key_arn
  log_retention_days = var.log_retention_days
  tracing_mode       = var.tracing_mode
  tags               = var.tags
}

resource "aws_lambda_permission" "transcripts" {
  statement_id   = "AllowTranscriptNotifications"
  action         = "lambda:InvokeFunction"
  function_name  = module.transcript_stats.function_name
  principal      = "s3.amazonaws.com"
  source_arn     = aws_s3_bucket.data.arn
  source_account = local.account_id
}

resource "aws_s3_bucket_notification" "transcripts" {
  bucket = aws_s3_bucket.data.id

  lambda_function {
    id                  = "chat-transcripts"
    lambda_function_arn = module.transcript_stats.function_arn
    events              = ["s3:ObjectCreated:*"]
    filter_prefix       = local.transcripts_prefix
    filter_suffix       = ".json"
  }

  depends_on = [aws_lambda_permission.transcripts]
}

# --- catalog and query ------------------------------------------------------------

resource "aws_glue_catalog_database" "contacts" {
  name        = local.database_name
  catalog_id  = local.account_id
  description = "Self-service contacts: one row per contact record, and conversation statistics per chat transcript"
  tags        = var.tags
}

locals {
  # Partition projection: a day is queryable as soon as its first object lands, and
  # nothing has to register partitions.
  projection = {
    "projection.enabled"          = "true"
    "projection.dt.type"          = "date"
    "projection.dt.format"        = "yyyy-MM-dd"
    "projection.dt.range"         = "${var.projection_start_date},NOW+1DAYS"
    "projection.dt.interval"      = "1"
    "projection.dt.interval.unit" = "DAYS"
  }

  tables = {
    contacts = {
      description = "One row per contact record delivery. At-least-once: keep the highest updated_epoch per contact_id."
      prefix      = local.records_prefix
      columns = [
        ["contact_id", "string"],
        ["channel", "string"],
        ["initiation_method", "string"],
        ["initiated_at", "string"],
        ["disconnected_at", "string"],
        ["duration_seconds", "bigint"],
        ["disconnect_reason", "string"],
        ["queue_name", "string"],
        ["outcome", "string"],
        ["contained", "boolean"],
        ["intent", "string"],
        ["verified", "boolean"],
        ["verification_outcome", "string"],
        ["verification_attempts", "bigint"],
        ["escalation_reason", "string"],
        ["tool_calls", "bigint"],
        ["tool_refusals", "bigint"],
        ["tool_errors", "bigint"],
        ["updated_epoch", "bigint"],
      ]
    }
    conversation_stats = {
      description = "One row per chat transcript object: how many customer turns and agent messages it holds."
      prefix      = local.stats_prefix
      columns = [
        ["contact_id", "string"],
        ["customer_turns", "bigint"],
        ["agent_messages", "bigint"],
        ["first_message_at", "string"],
        ["last_message_at", "string"],
        ["transcript_key", "string"],
      ]
    }
  }
}

resource "aws_glue_catalog_table" "this" {
  for_each = local.tables

  name          = each.key
  database_name = aws_glue_catalog_database.contacts.name
  catalog_id    = local.account_id
  description   = each.value.description
  table_type    = "EXTERNAL_TABLE"

  parameters = merge(local.projection, {
    classification              = "json"
    compressionType             = "gzip"
    "storage.location.template" = "s3://${aws_s3_bucket.data.bucket}/${each.value.prefix}dt=$${dt}/"
  })

  partition_keys {
    name = "dt"
    type = "string"
  }

  storage_descriptor {
    location      = "s3://${aws_s3_bucket.data.bucket}/${each.value.prefix}"
    input_format  = "org.apache.hadoop.mapred.TextInputFormat"
    output_format = "org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat"

    ser_de_info {
      serialization_library = "org.openx.data.jsonserde.JsonSerDe"
    }

    dynamic "columns" {
      for_each = each.value.columns

      content {
        name = columns.value[0]
        type = columns.value[1]
      }
    }
  }
}

resource "aws_athena_workgroup" "contacts" {
  name          = "${var.name_prefix}-contacts"
  description   = "Containment and escalation reporting over self-service contacts"
  force_destroy = !var.deletion_protection

  configuration {
    enforce_workgroup_configuration    = true
    publish_cloudwatch_metrics_enabled = true
    bytes_scanned_cutoff_per_query     = var.athena_bytes_scanned_cutoff

    result_configuration {
      output_location = "s3://${aws_s3_bucket.data.bucket}/athena-results/"

      encryption_configuration {
        encryption_option = "SSE_KMS"
        kms_key_arn       = var.kms_key_arn
      }
    }
  }

  tags = var.tags
}
