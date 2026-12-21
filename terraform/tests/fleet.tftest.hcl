# All AWS and archive operations use mock providers, including teardown.
mock_provider "aws" {
  mock_resource "aws_api_gateway_rest_api" {
    defaults = { execution_arn = "arn:aws:execute-api:us-west-2:477529581014:example" }
  }
  mock_data "aws_vpc" {
    defaults = { cidr_block = "10.100.0.0/16" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::477529581014:role/tvm-ci-stage-3020" }
  }
  mock_resource "aws_s3_bucket" {
    defaults = { arn = "arn:aws:s3:::tvm-jenkins-artifacts-prod" }
  }
  mock_resource "aws_iam_instance_profile" {
    defaults = { arn = "arn:aws:iam::477529581014:instance-profile/tvm-ci-cpu-small-prepare-cyops3020" }
  }
  mock_resource "aws_launch_template" {
    defaults = { latest_version = 12 }
  }
}
mock_provider "archive" {}

override_module {
  target = module.head_node
  outputs = {
    jenkins_head_ip = "192.0.2.1"
    controller = {
      private_ip = "10.100.0.10"
      arn        = "arn:aws:ec2:us-west-2:477529581014:instance/i-0123456789abcdef0"
      role       = "jenkins_fleet_role"
      role_arn   = "arn:aws:iam::477529581014:role/jenkins_fleet_role"
    }
  }
}

variables {
  tvm_bot_webhook_secret = "unused"
  tvm_bot_github_token   = "unused"
}

run "production" {
  command = apply
  assert {
    condition     = length(output.fleet_guard.groups) == 6 && length(output.fleet_guard.catalog) == 13
    error_message = "Missing stage cloud or route."
  }
  assert {
    condition = alltrue([
      for name in keys(local.stage_groups) :
      toset(module.Jenkins-Autoscalers[name].worker_security_groups) == toset([aws_security_group.stage.id])
    ])
    error_message = "Every stage launch template must use only the private worker security group."
  }
  assert {
    condition = length(aws_security_group.stage.egress) == 1 && alltrue([
      for rule in aws_security_group.stage.egress :
      rule.protocol == "tcp" && rule.from_port == 443 && rule.to_port == 443 &&
      toset(rule.cidr_blocks) == toset(["0.0.0.0/0"])
    ])
    error_message = "Stage workers require a single outbound rule for HTTPS."
  }
  assert {
    condition     = sha256(local.stage_boot) == "0cd333fc7ea0a5e97180dae14aa47cf612f9257a3e0a32f4d69acd754d745269"
    error_message = "Review the changed stage bootstrap before rolling out new worker pins."
  }
}
