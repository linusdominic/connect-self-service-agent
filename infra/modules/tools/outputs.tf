output "tool_function_names" {
  description = "Tool name to Lambda function name."
  value       = { for tool, function in module.tool : tool => function.function_name }
}

output "tool_function_arns" {
  description = "Tool name to Lambda function ARN. These are the AgentCore Gateway targets."
  value       = { for tool, function in module.tool : tool => function.function_arn }
}

output "session_function_name" {
  description = "Name of the function the contact flow invokes."
  value       = module.session.function_name
}

output "session_function_arn" {
  description = "ARN of the function the contact flow invokes."
  value       = module.session.function_arn
}
