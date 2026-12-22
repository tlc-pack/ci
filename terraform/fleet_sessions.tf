# Jenkins substitutes __ROOT__ only after checking the current build, SCM
# revision, trusted pipeline and helper hashes, stage path and requested label.
locals {
  sessions = { for name, s in local.stages : name => merge(s, {
    digest = local.catalog.images[s.repository]
    policy = {
      Version = "2012-10-17"
      Statement = concat(
        [
          {
            Effect    = "Allow"
            Action    = "ecr:GetAuthorizationToken"
            Resource  = "*"
            Condition = { StringEquals = { "aws:RequestedRegion" = local.region } }
          },
          { Effect = "Allow", Action = local.ecr_pull, Resource = "${local.prefix}${s.repository}" }
        ],
        [for folder in compact([s.read]) : {
          Effect    = "Allow"
          Action    = "s3:ListBucket"
          Resource  = local.bucket
          Condition = { StringEquals = { "s3:prefix" = "__ROOT__/${folder}/" } }
        }],
        [for folder in compact([s.read]) : {
          Effect   = "Allow"
          Action   = "s3:GetObject"
          Resource = "${local.bucket}/__ROOT__/${folder}/dist/*.whl"
        }],
        [for path in compact([s.write]) : {
          Effect   = "Allow"
          Action   = "s3:PutObject"
          Resource = "${local.bucket}/__ROOT__/${path}"
        }],
        [
          {
            Effect    = "Deny"
            Action    = "ecr:GetAuthorizationToken"
            Resource  = "*"
            Condition = { StringNotEquals = { "aws:RequestedRegion" = local.region } }
          },
          { Effect = "Deny", Action = local.ecr_pull, NotResource = "${local.prefix}${s.repository}" }
        ],
        [for folder in compact([s.read]) : {
          Effect      = "Deny"
          Action      = "s3:ListBucket"
          NotResource = local.bucket
        }],
        [for folder in compact([s.read]) : {
          Effect    = "Deny"
          Action    = "s3:ListBucket"
          Resource  = "*"
          Condition = { StringNotEquals = { "s3:prefix" = "__ROOT__/${folder}/" } }
        }],
        [for folder in compact([s.read]) : {
          Effect      = "Deny"
          Action      = "s3:GetObject"
          NotResource = "${local.bucket}/__ROOT__/${folder}/dist/*.whl"
        }],
        [for path in compact([s.write]) : {
          Effect      = "Deny"
          Action      = "s3:PutObject"
          NotResource = "${local.bucket}/__ROOT__/${path}"
        }],
        [{
          Effect = "Deny"
          NotAction = concat(
            ["sts:GetCallerIdentity", "ecr:GetAuthorizationToken"], local.ecr_pull,
            s.read != null ? ["s3:ListBucket", "s3:GetObject"] : [],
            s.write != null ? ["s3:PutObject"] : []
          )
          Resource = "*"
        }]
      )
    }
  }) }
}

output "fleet_guard" {
  description = "Non-secret deployment inputs for the Jenkins single-use worker hook."
  value = {
    region  = local.region
    account = local.account
    sourceSha256 = { for file in [
      "fleet/catalog.json", "fleet/docker-guard.sh", "fleet/worker.sh.tftpl",
      "vars/tvm-ci-prod.auto.tfvars"
    ] : file => filesha256("${path.module}/${file}") }
    # The ASG selects a numbered version at runtime, including during rollback.
    bootSha256 = sha256(local.stage_boot)
    groups = { for name, label in local.stage_groups :
      name => { template = module.Jenkins-Autoscalers[name].launch_template_id, label = label }
    }
    catalog           = local.sessions
    vpc               = var.vpc_id
    subnets           = sort(local.agent_subnet_ids)
    sg                = aws_security_group.stage.id
    profile           = aws_iam_instance_profile.prepare.arn
    role              = aws_iam_role.stage.arn
    files             = local.catalog.files
    helpers           = local.catalog.helpers
    bucket            = local.bucket
    docsFirstBuild    = local.catalog.docsFirstBuild
    docsFirstRevision = local.catalog.docsFirstRevision
  }
  depends_on = [aws_iam_role_policy.stage, aws_iam_role_policy.broker, aws_iam_role_policy.docs]
}
