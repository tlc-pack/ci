terraform {
  required_version = ">= 1.1.9, < 2.0.0"
}

locals {
  stock_startup = templatefile("${path.module}/templates/autoscaler_startup_script.sh.tpl", {
    jenkins_pub_key          = var.jenkins_pub_key
    executor_access_pub_keys = var.executor_access_pub_keys
  })
  # Keep the access setup for Prepare after the Docker guard. Reject a
  # changed stock header instead of silently skipping the guard.
  prepare_startup = var.prepare_guard == "" ? local.stock_startup : join("", [
    "#! /usr/bin/env bash\n", var.prepare_guard,
    regex("(?s)^#! /usr/bin/env bash\n(.*)$", local.stock_startup)[0]
  ])
  autoscaler_startup_script = var.worker_boot != null ? var.worker_boot : local.prepare_startup
}
data "aws_ami" "agent-image" {
  count       = var.ami_id == null ? 1 : 0
  most_recent = true
  owners      = ["self"]

  filter {
    name   = "name"
    values = ["${var.image_family}*"]
  }

  filter {
    name   = "virtualization-type"
    values = ["hvm"]
  }

  filter {
    name   = "root-device-type"
    values = ["ebs"]
  }
}

resource "aws_launch_template" "autoscaler" {
  image_id    = var.ami_id != null ? var.ami_id : data.aws_ami.agent-image[0].id
  name_prefix = var.autoscaler_name
  key_name    = var.global_access_key_name
  user_data   = base64encode(local.autoscaler_startup_script)
  dynamic "metadata_options" {
    for_each = var.ami_id == null ? [] : [1]
    content {
      http_endpoint               = "enabled"
      http_tokens                 = "required"
      http_put_response_hop_limit = 1
      http_protocol_ipv6          = "disabled"
      instance_metadata_tags      = "disabled"
    }
  }
  block_device_mappings {
    device_name = "/dev/sda1"
    ebs {
      volume_size = 150
    }
  }
  iam_instance_profile {
    name = var.jenkins_instance_profile
  }
  vpc_security_group_ids = var.security_groups
  instance_type          = var.agent_instance_type
}

# tflint-ignore: terraform_required_providers
resource "aws_autoscaling_group" "agents" {
  name                  = var.autoscaler_name
  min_size              = var.min_size
  max_size              = var.max_size
  vpc_zone_identifier   = var.subnet_ids
  protect_from_scale_in = false
  suspended_processes   = var.suspended_processes

  mixed_instances_policy {
    instances_distribution {
      on_demand_base_capacity                  = var.on_demand_base_capacity
      on_demand_percentage_above_base_capacity = var.on_demand_percentage_above_base_capacity
      spot_allocation_strategy                 = "price-capacity-optimized"
    }

    launch_template {
      launch_template_specification {
        launch_template_id = aws_launch_template.autoscaler.id
        version            = aws_launch_template.autoscaler.latest_version
      }

      dynamic "override" {
        for_each = var.additional_instance_types
        content {
          instance_type = override.value
        }
      }
    }
  }
  lifecycle {
    ignore_changes = [
      # Jenkins managing scaling protection, so we ignore those changes
      protect_from_scale_in,
      # Never remove operational containment holds during a routine apply.
      suspended_processes,
    ]
  }
}
