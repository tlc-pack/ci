output "worker_security_groups" {
  value = aws_launch_template.autoscaler.vpc_security_group_ids
}

output "launch_template_id" {
  value = aws_launch_template.autoscaler.id
}
