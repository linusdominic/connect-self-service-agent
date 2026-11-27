output "instance_id" {
  description = "Connect instance id."
  value       = aws_connect_instance.this.id
}

output "instance_arn" {
  description = "Connect instance ARN."
  value       = aws_connect_instance.this.arn
}

output "access_url" {
  description = "Access URL of the instance. The gateway's discovery URL is under it."
  value       = "https://${var.instance_alias}.my.connect.aws"
}

output "inbound_flow_arn" {
  description = "ARN of the inbound self-service flow."
  value       = aws_connect_contact_flow.inbound.arn
}

output "escalation_queue_arn" {
  description = "ARN of the escalation queue."
  value       = aws_connect_queue.escalations.arn
}

output "ai_agent_security_profile_id" {
  description = "Security profile to select on the AI agent."
  value       = aws_connect_security_profile.ai_agent.security_profile_id
}
