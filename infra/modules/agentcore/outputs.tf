output "gateway_id" {
  description = "Identifier of the gateway."
  value       = aws_bedrockagentcore_gateway.tools.gateway_id
}

output "gateway_url" {
  description = "MCP endpoint of the gateway."
  value       = aws_bedrockagentcore_gateway.tools.gateway_url
}

output "target_names" {
  description = "Tool name to gateway target name."
  value       = { for tool, target in aws_bedrockagentcore_gateway_target.tool : tool => target.name }
}
