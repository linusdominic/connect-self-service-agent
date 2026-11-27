# The tool layer: one Lambda function per tool, each with its own role, plus the
# function the contact flow invokes to start and summarise a session.
#
# One function per tool is what makes least privilege real. get_balance can read an
# account and append to its own contact's tool log, and that is all its role allows;
# only verify_identity can read the pepper or publish a one-time code.

locals {
  accounts = var.accounts_table.arn
  sessions = var.sessions_table.arn
  requests = var.requests_table.arn

  # Every tool reads its contact's session and appends to the tool log.
  session_access = { sid = "ContactSession", actions = ["dynamodb:GetItem", "dynamodb:UpdateItem"], resources = [local.sessions] }

  tools = {
    verify_identity = {
      description = "Checks knowledge answers or a one-time code against the account; counts attempts and locks after three"
      statements = [
        local.session_access,
        { sid = "ReadAndLockAccount", actions = ["dynamodb:GetItem", "dynamodb:UpdateItem"], resources = [local.accounts] },
        { sid = "ReadPepper", actions = ["secretsmanager:GetSecretValue"], resources = [var.kba_pepper_secret_arn] },
        { sid = "SendOneTimeCode", actions = ["sns:Publish"], resources = [var.one_time_code_topic_arn] },
      ]
      environment = {
        KBA_PEPPER_SECRET_ARN   = var.kba_pepper_secret_arn
        ONE_TIME_CODE_TOPIC_ARN = var.one_time_code_topic_arn
      }
    }
    get_balance = {
      description = "Balance and payoff amount for the account the contact is verified for"
      statements = [
        local.session_access,
        { sid = "ReadAccount", actions = ["dynamodb:GetItem"], resources = [local.accounts] },
      ]
      environment = {}
    }
    get_next_payment = {
      description = "Next due date and amount for the account the contact is verified for"
      statements = [
        local.session_access,
        { sid = "ReadAccount", actions = ["dynamodb:GetItem"], resources = [local.accounts] },
      ]
      environment = {}
    }
    change_payment_date = {
      description = "Moves the next due date within policy, once per cycle, with a conditional write"
      statements = [
        local.session_access,
        { sid = "ReadAndUpdateAccount", actions = ["dynamodb:GetItem", "dynamodb:UpdateItem"], resources = [local.accounts] },
      ]
      environment = {}
    }
    request_callback = {
      description = "Stores one callback request per contact"
      statements = [
        local.session_access,
        { sid = "WriteRequest", actions = ["dynamodb:PutItem", "dynamodb:GetItem"], resources = [local.requests] },
      ]
      environment = {}
    }
    create_case = {
      description = "Stores one case per category per contact"
      statements = [
        local.session_access,
        { sid = "WriteRequest", actions = ["dynamodb:PutItem", "dynamodb:GetItem"], resources = [local.requests] },
      ]
      environment = {}
    }
  }

  table_environment = merge(
    {
      ACCOUNTS_TABLE = var.accounts_table.name
      SESSIONS_TABLE = var.sessions_table.name
      REQUESTS_TABLE = var.requests_table.name
    },
    var.business_date == null ? {} : { BUSINESS_DATE = var.business_date },
  )

  # The tables, the secret and the topic are encrypted with a customer managed key, so
  # each role needs to use that key, and only through those services.
  key_statement = {
    sid       = "UseDataKeyThroughServices"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
    resources = [var.kms_key_arn]
  }
}

data "aws_region" "current" {}

data "aws_iam_policy_document" "tool" {
  for_each = local.tools

  dynamic "statement" {
    for_each = each.value.statements

    content {
      sid       = statement.value.sid
      effect    = "Allow"
      actions   = statement.value.actions
      resources = statement.value.resources
    }
  }

  statement {
    sid       = local.key_statement.sid
    effect    = "Allow"
    actions   = local.key_statement.actions
    resources = local.key_statement.resources

    condition {
      test     = "StringLike"
      variable = "kms:ViaService"
      values = [
        "dynamodb.${data.aws_region.current.region}.amazonaws.com",
        "secretsmanager.${data.aws_region.current.region}.amazonaws.com",
        "sns.${data.aws_region.current.region}.amazonaws.com",
      ]
    }
  }
}

module "tool" {
  source   = "../lambda_function"
  for_each = local.tools

  name               = "${var.name_prefix}-${replace(each.key, "_", "-")}"
  description        = each.value.description
  handler            = "contact_tools.lambda_entry.tool_handler"
  package_path       = var.package_path
  architecture       = var.lambda_architecture
  timeout_seconds    = 10
  environment        = merge(local.table_environment, each.value.environment, { TOOL_NAME = each.key })
  policy_json        = data.aws_iam_policy_document.tool[each.key].json
  kms_key_arn        = var.kms_key_arn
  log_retention_days = var.log_retention_days
  tracing_mode       = var.tracing_mode
  tags               = var.tags
}

# --- the function the contact flow invokes ------------------------------------------

data "aws_iam_policy_document" "session" {
  statement {
    sid       = "StartAndReadSession"
    effect    = "Allow"
    actions   = ["dynamodb:GetItem", "dynamodb:PutItem"]
    resources = [local.sessions]
  }

  statement {
    sid       = local.key_statement.sid
    effect    = "Allow"
    actions   = local.key_statement.actions
    resources = local.key_statement.resources

    condition {
      test     = "StringLike"
      variable = "kms:ViaService"
      values   = ["dynamodb.${data.aws_region.current.region}.amazonaws.com"]
    }
  }
}

module "session" {
  source = "../lambda_function"

  name               = "${var.name_prefix}-contact-session"
  description        = "Invoked by the contact flow: starts a contact's session and summarises it into contact attributes"
  handler            = "contact_tools.lambda_entry.session_handler"
  package_path       = var.package_path
  architecture       = var.lambda_architecture
  timeout_seconds    = 8
  environment        = local.table_environment
  policy_json        = data.aws_iam_policy_document.session.json
  kms_key_arn        = var.kms_key_arn
  log_retention_days = var.log_retention_days
  tracing_mode       = var.tracing_mode
  tags               = var.tags
}
