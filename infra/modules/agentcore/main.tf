# Amazon Bedrock AgentCore Gateway: the six tool functions exposed as MCP tools. This
# is the endpoint Amazon Connect's orchestrator AI agent calls, and the same endpoint
# serves voice and chat.
#
# The tool definitions come from infra/tool_schemas.json, which is generated from the
# Python tool contract (`make schemas`), so the gateway advertises exactly what the
# functions accept.

data "aws_iam_policy_document" "assume" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["bedrock-agentcore.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }
  }
}

data "aws_caller_identity" "current" {}

data "aws_iam_policy_document" "invoke" {
  statement {
    sid       = "InvokeToolFunctions"
    effect    = "Allow"
    actions   = ["lambda:InvokeFunction"]
    resources = values(var.tool_function_arns)
  }
}

resource "aws_iam_role" "gateway" {
  name               = "${var.name_prefix}-gateway"
  description        = "Lets the AgentCore gateway invoke the six tool functions and nothing else"
  assume_role_policy = data.aws_iam_policy_document.assume.json
  tags               = var.tags
}

resource "aws_iam_role_policy" "gateway" {
  name   = "invoke-tools"
  role   = aws_iam_role.gateway.id
  policy = data.aws_iam_policy_document.invoke.json
}

resource "aws_bedrockagentcore_gateway" "tools" {
  name            = "${var.name_prefix}-tools"
  description     = "Servicing tools for the self-service agent"
  role_arn        = aws_iam_role.gateway.arn
  protocol_type   = "MCP"
  authorizer_type = "CUSTOM_JWT"
  kms_key_arn     = var.kms_key_arn

  # Amazon Connect signs the tokens it sends. The gateway trusts the instance's own
  # discovery document and accepts only the audience named for this integration.
  authorizer_configuration {
    custom_jwt_authorizer {
      discovery_url    = "${var.connect_access_url}/.well-known/openid-configuration"
      allowed_audience = [var.connect_integration_identifier]
    }
  }

  protocol_configuration {
    mcp {
      supported_versions = var.mcp_versions
      instructions       = "Loan servicing tools. Every call acts for one contact; account tools require that contact to be verified."
    }
  }

  tags = var.tags
}

locals {
  tools = { for schema in jsondecode(file(var.tool_schemas_file)) : schema.tool => schema }
}

resource "aws_bedrockagentcore_gateway_target" "tool" {
  for_each = local.tools

  gateway_identifier = aws_bedrockagentcore_gateway.tools.gateway_id
  name               = each.value.target
  description        = each.value.description

  credential_provider_configuration {
    gateway_iam_role {}
  }

  target_configuration {
    mcp {
      lambda {
        lambda_arn = var.tool_function_arns[each.key]

        tool_schema {
          inline_payload {
            name        = each.key
            description = each.value.description

            input_schema {
              type = "object"

              dynamic "property" {
                for_each = each.value.properties

                content {
                  name        = property.value.name
                  type        = property.value.type
                  description = property.value.description
                  required    = property.value.required
                }
              }
            }
          }
        }
      }
    }
  }

  depends_on = [aws_iam_role_policy.gateway]
}
