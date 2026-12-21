output "jenkins_head_ip" {
  value = aws_eip.static.public_ip
}

output "controller" {
  value = {
    private_ip = aws_instance.jenkins_head_node.private_ip
    arn        = aws_instance.jenkins_head_node.arn
    role       = aws_iam_role.jenkins_fleet.name
    role_arn   = aws_iam_role.jenkins_fleet.arn
  }
}
