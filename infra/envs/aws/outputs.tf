output "connect_access_url" {
  description = "Where to sign in to the Connect admin site."
  value       = module.connect.access_url
}

output "connect_instance_id" {
  description = "Connect instance id."
  value       = module.connect.instance_id
}

output "inbound_flow_arn" {
  description = "Flow to attach to the chat widget and the phone number."
  value       = module.connect.inbound_flow_arn
}

output "ai_agent_security_profile_id" {
  description = "Security profile to select on the AI agent."
  value       = module.connect.ai_agent_security_profile_id
}

output "gateway_url" {
  description = "MCP endpoint to register in Connect as an MCP server integration."
  value       = module.agentcore.gateway_url
}

output "gateway_targets" {
  description = "Tool name to gateway target name."
  value       = module.agentcore.target_names
}

output "kba_pepper_secret_arn" {
  description = "Secret to set once, out of band, before the first contact."
  value       = module.data.kba_pepper_secret_arn
}

output "one_time_code_topic_arn" {
  description = "Topic the SMS sender subscribes to."
  value       = module.data.one_time_code_topic_arn
}

output "data_bucket" {
  description = "Bucket holding transcripts and the lake."
  value       = module.pipeline.data_bucket
}

output "glue_database" {
  description = "Glue database with the contacts and conversation_stats tables."
  value       = module.pipeline.glue_database
}

output "athena_workgroup" {
  description = "Workgroup the reports run in."
  value       = module.pipeline.athena_workgroup
}
