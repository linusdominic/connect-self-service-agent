# The state the tool layer owns: loan accounts, per-contact sessions, and the callbacks
# and cases opened during contacts. Plus the two things identity verification needs:
# the pepper for the knowledge-answer digests and the topic one-time codes go out on.

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}
data "aws_region" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition
  region     = data.aws_region.current.region
}

# --- encryption -------------------------------------------------------------------

data "aws_iam_policy_document" "key" {
  statement {
    sid       = "DelegateToIam"
    effect    = "Allow"
    actions   = ["kms:*"]
    resources = ["*"]

    principals {
      type        = "AWS"
      identifiers = ["arn:${local.partition}:iam::${local.account_id}:root"]
    }
  }

  statement {
    sid       = "CloudWatchLogsEncryptsLogGroups"
    effect    = "Allow"
    actions   = ["kms:Encrypt", "kms:Decrypt", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:DescribeKey"]
    resources = ["*"]

    principals {
      type        = "Service"
      identifiers = ["logs.${local.region}.amazonaws.com"]
    }

    condition {
      test     = "ArnLike"
      variable = "kms:EncryptionContext:aws:logs:arn"
      values   = ["arn:${local.partition}:logs:${local.region}:${local.account_id}:log-group:*"]
    }
  }
}

resource "aws_kms_key" "data" {
  description             = "${var.name_prefix}: accounts, sessions, contact records and transcripts"
  enable_key_rotation     = true
  deletion_window_in_days = var.kms_deletion_window_days
  policy                  = data.aws_iam_policy_document.key.json
  tags                    = var.tags
}

resource "aws_kms_alias" "data" {
  name          = "alias/${var.name_prefix}"
  target_key_id = aws_kms_key.data.key_id
}

# --- tables -----------------------------------------------------------------------

# Loan accounts. In production this table is a read model fed from the servicing
# system of record; the tools are its only other writer (due-date changes, lockouts).
resource "aws_dynamodb_table" "accounts" {
  name                        = "${var.name_prefix}-accounts"
  billing_mode                = "PAY_PER_REQUEST"
  hash_key                    = "account_id"
  deletion_protection_enabled = var.deletion_protection

  attribute {
    name = "account_id"
    type = "S"
  }

  point_in_time_recovery {
    enabled = true
  }

  server_side_encryption {
    enabled     = true
    kms_key_arn = aws_kms_key.data.arn
  }

  tags = merge(var.tags, { DataClass = "customer-account" })
}

# One item per contact: verification state and the tool log. Expires a day after the
# contact started; the contact record in the lake is the durable copy.
resource "aws_dynamodb_table" "sessions" {
  name                        = "${var.name_prefix}-contact-sessions"
  billing_mode                = "PAY_PER_REQUEST"
  hash_key                    = "contact_id"
  deletion_protection_enabled = var.deletion_protection

  attribute {
    name = "contact_id"
    type = "S"
  }

  ttl {
    attribute_name = "expires_at"
    enabled        = true
  }

  point_in_time_recovery {
    enabled = true
  }

  server_side_encryption {
    enabled     = true
    kms_key_arn = aws_kms_key.data.arn
  }

  tags = merge(var.tags, { DataClass = "session" })
}

# Callbacks and cases. The key (contact_id, request_key) is what makes a repeated
# request a no-op: the second put fails its condition and the first is returned.
resource "aws_dynamodb_table" "requests" {
  name                        = "${var.name_prefix}-service-requests"
  billing_mode                = "PAY_PER_REQUEST"
  hash_key                    = "contact_id"
  range_key                   = "request_key"
  deletion_protection_enabled = var.deletion_protection

  attribute {
    name = "contact_id"
    type = "S"
  }

  attribute {
    name = "request_key"
    type = "S"
  }

  point_in_time_recovery {
    enabled = true
  }

  server_side_encryption {
    enabled     = true
    kms_key_arn = aws_kms_key.data.arn
  }

  tags = merge(var.tags, { DataClass = "service-request" })
}

# --- identity verification ----------------------------------------------------------

# Key for the HMAC over knowledge answers and one-time codes. Terraform creates the
# secret and never sees its value: `make seed` writes one locally, and on AWS it is
# set once out of band (docs/deploying-to-aws.md).
resource "aws_secretsmanager_secret" "kba_pepper" {
  name                    = "${var.name_prefix}/kba-pepper"
  description             = "HMAC key for identity-verification digests"
  kms_key_id              = aws_kms_key.data.arn
  recovery_window_in_days = var.secret_recovery_window_days
  tags                    = var.tags
}

# One-time codes are published here. The subscriber is whatever sends text messages
# for the lender; this stack does not send SMS itself.
resource "aws_sns_topic" "one_time_codes" {
  name              = "${var.name_prefix}-one-time-codes"
  kms_master_key_id = aws_kms_key.data.arn
  tags              = var.tags
}
