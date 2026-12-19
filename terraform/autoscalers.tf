locals {
  agent_subnet_ids = [for name, subnet in var.private_subnet_ids :
    subnet if split("-", name)[0] == "agents"
  ]
}

resource "aws_iam_role" "autoscalers" {
  name        = "autoscalers_role"
  description = "Legacy workers retained without artifact or registry access"
  # Terraform's "jsonencode" function converts a
  assume_role_policy = <<EOF
{
    "Version": "2012-10-17",
    "Statement": [
        {
            "Action": "sts:AssumeRole",
            "Principal": {
               "Service": "ec2.amazonaws.com"
            },
            "Effect": "Allow",
            "Sid": ""
        }
    ]
}
EOF
}

resource "aws_iam_role_policy" "autoscalers" {
  name = "describeTags"
  role = aws_iam_role.autoscalers.id


  # Keep the legacy profile address for retained workers. Never restore the
  # old shared registry writer when importing the incident-time resources.
  policy = local.worker_deny
}

resource "aws_iam_instance_profile" "autoscalers" {
  name = "autoscalers_instance_profile"
  role = aws_iam_role.autoscalers.name
}

module "Jenkins-Autoscalers" {
  for_each        = var.autoscaler_types
  source          = "./modules/autoscaler"
  autoscaler_name = each.key
  subnet_ids      = var.is_private || contains(local.private_labels, each.value.labels) ? local.agent_subnet_ids : local.frontend_subnet_ids
  # Preserve the inactive legacy ARM and secondary Prepare pools.
  suspended_processes                      = contains(["ARM", "CPU-SMALL"], each.value.labels) ? ["Launch", "Terminate"] : []
  ami_id                                   = lookup(local.agent_images, each.value.labels, null)
  worker_boot                              = contains(keys(local.stage_groups), each.key) ? local.stage_boot : null
  prepare_guard                            = contains(local.prepare_labels, each.value.labels) ? local.bridge_guard : ""
  security_groups                          = contains(keys(local.stage_groups), each.key) ? [aws_security_group.stage.id] : [aws_security_group.ssh_inbound.id, aws_security_group.egress.id]
  image_family                             = each.value.image_family
  agent_instance_type                      = each.value.agent_instance_type
  jenkins_pub_key                          = var.jenkins_pub_key
  jenkins_instance_profile                 = contains(keys(local.agent_images), each.value.labels) ? aws_iam_instance_profile.prepare.name : aws_iam_instance_profile.autoscalers.name
  executor_access_pub_keys                 = var.executor_access_pub_keys
  min_size                                 = each.value.min_size
  max_size                                 = each.value.max_size
  on_demand_base_capacity                  = each.value.on_demand_base_capacity
  on_demand_percentage_above_base_capacity = each.value.on_demand_percentage_above_base_capacity
  additional_instance_types                = lookup(each.value, "additional_instance_types", [])
}
