output "worker" {
  value = {
    template = aws_launch_template.autoscaler.id
    version  = aws_launch_template.autoscaler.latest_version
    ami      = aws_launch_template.autoscaler.image_id
  }
}
