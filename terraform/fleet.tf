# The worker role cannot pull images or read artifacts. Jenkins brokers a
# separate tagged session for one running stage on one verified instance.
locals {
  controller = module.head_node.controller
  catalog    = jsondecode(file("${path.module}/fleet/catalog.json"))
  stages     = local.catalog.stages
  account    = split(":", var.account_role_arn)[4]
  region     = var.aws_default_region
  registry   = "${local.account}.dkr.ecr.${local.region}.amazonaws.com"
  bucket     = aws_s3_bucket.artifacts-bucket.arn
  prefix     = "arn:aws:ecr:${local.region}:${local.account}:repository/"

  prepare_labels = ["CPU-SMALL", "CPU-SMALL-SPOT"]
  stage_labels   = ["CPU", "CPU-SPOT", "GPU", "GPU-SPOT", "ARM-GRAVITON3", "ARM-GRAVITON3-SPOT"]
  private_labels = concat(local.stage_labels, ["CPU-SMALL-SPOT"])
  stage_groups   = { for name, spec in var.autoscaler_types : name => spec.labels if contains(local.stage_labels, spec.labels) }
  agent_images = merge(
    { for label in concat(local.prepare_labels, ["CPU", "CPU-SPOT"]) : label => var.fleet_amis.cpu },
    { for label in ["GPU", "GPU-SPOT"] : label => var.fleet_amis.gpu },
    { for label in ["ARM-GRAVITON3", "ARM-GRAVITON3-SPOT"] : label => var.fleet_amis.arm }
  )
  bridge_guard = file("${path.module}/fleet/docker-guard.sh")
  stage_boot = templatefile("${path.module}/fleet/worker.sh.tftpl", {
    guard    = local.bridge_guard
    region   = local.region
    key      = regex("^ssh-ed25519 [A-Za-z0-9+/]{68}", var.jenkins_pub_key)
    head     = local.controller.private_ip
    dns      = cidrhost(data.aws_vpc.main.cidr_block, 2)
    pins     = join("\n", [for repo, digest in local.catalog.images : "      '${repo}@${digest}') ;;"])
    registry = local.registry
    tag      = local.catalog.tag
  })
  recovery_tags = { TVMRecovery = "CYOPS-3020-00252d6fd1c2aefa" }
}

resource "aws_security_group" "stage" {
  # checkov:skip=CKV2_AWS_5:Attachment crosses the autoscaler module. fleet.tftest.hcl checks all six launch templates.
  name = "tvm-ci-stage-private-3020"
  # Existing description is immutable. Preserve it when adopting the group.
  description = "TVM single-use workers CYOPS-3020-00252d6fd1c2aefa boot 7f12c7ca03f74ae0"
  vpc_id      = var.vpc_id
  tags        = local.recovery_tags
  ingress {
    description = "Jenkins controller SSH to single-use workers"
    protocol    = "tcp"
    from_port   = 22
    to_port     = 22
    cidr_blocks = ["${local.controller.private_ip}/32"]
  }
  # GitHub, registries and dependency mirrors use changing public addresses.
  # fleet.tftest.hcl locks this rule to TCP 443 and rejects extra rules.
  #trivy:ignore:AWS-0104
  egress {
    description = "HTTPS for source, images, dependencies and artifacts via NAT"
    protocol    = "tcp"
    from_port   = 443
    to_port     = 443
    cidr_blocks = ["0.0.0.0/0"]
  }
}
