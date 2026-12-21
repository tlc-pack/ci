locals {
  worker_deny = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Deny", NotAction = "sts:GetCallerIdentity", Resource = "*" }]
  })

  # Only the controller instance can mint sessions. The stage and run tags
  # must both be present, and neither an arbitrary tag nor a PR deploy is valid.
  tag_keys = { "aws:TagKeys" = ["TvmRun", "TvmStage"] }
  source   = { "ec2:SourceInstanceARN" = local.controller.arn }
  # Use literal stage names in StringLike alongside the run pattern to keep
  # four independent trust statements inside the default 2,048 character limit.
  run_roots = { tvm = "tvm", tirx = "tvm/tvm-tirx" }
  stage_trust = [for repo, path in local.run_roots : {
    Effect    = "Allow"
    Action    = ["sts:AssumeRole", "sts:TagSession"]
    Principal = { AWS = local.controller.role_arn }
    Condition = {
      ArnEquals = local.source
      StringLike = {
        "aws:RequestTag/TvmStage" = [for name, s in local.stages : name if(s.job == "tvm-tirx") == (repo == "tirx")]
        "aws:RequestTag/TvmRun"   = ["${path}/PR-?*/?*", "${path}/main/?*"]
      }
      StringNotLike               = { "aws:RequestTag/TvmRun" = "${path}/PR-21219/*" }
      "ForAllValues:StringEquals" = local.tag_keys
    }
  }]
  docs_trust = [for repo, path in local.run_roots : {
    Effect    = "Allow"
    Action    = ["sts:AssumeRole", "sts:TagSession"]
    Principal = { AWS = local.controller.role_arn }
    Condition = {
      ArnEquals = local.source
      StringLike = {
        "aws:RequestTag/TvmStage" = "${repo}.deploy"
        "aws:RequestTag/TvmRun"   = "${path}/main/?*"
      }
      "ForAllValues:StringEquals" = local.tag_keys
    }
  }]

  # Group identical resources to keep the role below the IAM inline policy
  # quota. Each AssumeRole request is narrowed again to one concrete run.
  run_prefix     = "$${aws:PrincipalTag/TvmRun}/"
  pulls          = { for name, s in local.stages : s.repository => name... }
  reads          = { for name, s in local.stages : s.read => name... if s.read != null }
  writes         = { for name, s in local.stages : s.write => name... if s.write != null }
  ecr_pull       = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
  tvm_deploy_tag = { "aws:PrincipalTag/TvmStage" = "tvm.deploy" }
  stage_data = concat(
    # TVM requests one file with --path docs.tgz. Only TIRX lists a prefix.
    [
      {
        Effect    = "Deny"
        NotAction = "s3:GetObject"
        Resource  = "*"
        Condition = { StringEquals = local.tvm_deploy_tag }
      },
      {
        Effect   = "Allow"
        Action   = "s3:GetObject"
        Resource = "${local.bucket}/${local.run_prefix}docs/docs.tgz"
        Condition = {
          StringEquals = local.tvm_deploy_tag
          StringLike   = { "aws:PrincipalTag/TvmRun" = "tvm/main/?*" }
        }
      }
    ],
    [
      {
        Effect    = "Deny"
        NotAction = concat(["sts:GetCallerIdentity", "ecr:GetAuthorizationToken"], local.ecr_pull, ["s3:ListBucket", "s3:GetObject", "s3:PutObject"])
        Resource  = "*"
      },
      {
        Effect    = "Allow"
        Action    = "ecr:GetAuthorizationToken"
        Resource  = "*"
        Condition = { StringEquals = { "aws:RequestedRegion" = local.region, "aws:PrincipalTag/TvmStage" = keys(local.stages) } }
      }
    ],
    [for repo, stages in local.pulls : {
      Effect    = "Allow"
      Action    = local.ecr_pull
      Resource  = "${local.prefix}${repo}"
      Condition = { StringEquals = { "aws:PrincipalTag/TvmStage" = stages } }
    }],
    [for folder, stages in local.reads : {
      Effect    = "Allow"
      Action    = "s3:ListBucket"
      Resource  = local.bucket
      Condition = { StringEquals = { "aws:PrincipalTag/TvmStage" = stages, "s3:prefix" = "${local.run_prefix}${folder}/" } }
    }],
    [for folder, stages in local.reads : {
      Effect    = "Allow"
      Action    = "s3:GetObject"
      Resource  = "${local.bucket}/${local.run_prefix}${folder}/dist/*.whl"
      Condition = { StringEquals = { "aws:PrincipalTag/TvmStage" = stages } }
    }],
    [for path, stages in local.writes : {
      Effect    = "Allow"
      Action    = "s3:PutObject"
      Resource  = "${local.bucket}/${local.run_prefix}${path}"
      Condition = { StringEquals = { "aws:PrincipalTag/TvmStage" = stages } }
    }]
  )
  deploy_tag = { "aws:PrincipalTag/TvmStage" = "tirx.deploy" }
  docs_main  = { "aws:PrincipalTag/TvmRun" = "tvm/tvm-tirx/main/?*" }
}

resource "aws_iam_role" "prepare" {
  name = "tvm-ci-cpu-small-prepare-cyops3020"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { Service = "ec2.amazonaws.com" }, Action = "sts:AssumeRole" }]
  })
}

resource "aws_iam_role_policy" "prepare" {
  role   = aws_iam_role.prepare.name
  name   = "PrepareOnly"
  policy = local.worker_deny
}

resource "aws_iam_instance_profile" "prepare" {
  name       = aws_iam_role.prepare.name
  role       = aws_iam_role.prepare.name
  depends_on = [aws_iam_role_policy.prepare]
}

resource "aws_iam_role" "stage" {
  name                 = "tvm-ci-stage-3020"
  description          = "TVM Jenkins single-use worker stage sessions CYOPS-3020"
  max_session_duration = 3600
  tags                 = local.recovery_tags
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = concat(local.stage_trust, local.docs_trust)
  })
}

resource "aws_iam_role_policy" "stage" {
  role   = aws_iam_role.stage.name
  name   = "TVMStageData3020"
  policy = jsonencode({ Version = "2012-10-17", Statement = local.stage_data })
}

resource "aws_iam_role_policy" "docs" {
  role = aws_iam_role.stage.name
  name = "TVMTirxDocsRead3020"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect    = "Deny"
        NotAction = ["s3:ListBucket", "s3:GetObject"]
        Resource  = "*"
        Condition = { StringEquals = local.deploy_tag }
      },
      {
        Effect   = "Allow"
        Action   = "s3:ListBucket"
        Resource = local.bucket
        Condition = {
          StringLike   = local.docs_main
          StringEquals = merge(local.deploy_tag, { "s3:prefix" = "${local.run_prefix}docs/" })
        }
      },
      {
        Effect    = "Allow"
        Action    = "s3:GetObject"
        Resource  = "${local.bucket}/${local.run_prefix}docs/docs.tgz"
        Condition = { StringEquals = local.deploy_tag, StringLike = local.docs_main }
      }
    ]
  })
}

resource "aws_iam_role_policy" "broker" {
  role = local.controller.role
  name = "TVMStageBroker3020"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = "ec2:GetConsoleOutput"
        Resource = "arn:aws:ec2:${local.region}:${local.account}:instance/*"
        Condition = {
          StringEquals = { "ec2:ResourceTag/aws:autoscaling:groupName" = keys(local.stage_groups) }
          ArnEquals    = local.source
        }
      },
      {
        Effect   = "Allow"
        Action   = ["sts:AssumeRole", "sts:TagSession"]
        Resource = aws_iam_role.stage.arn
        Condition = {
          Null                        = { "aws:RequestTag/TvmRun" = "false", "aws:RequestTag/TvmStage" = "false" }
          "ForAllValues:StringEquals" = local.tag_keys
          ArnEquals                   = local.source
        }
      }
    ]
  })
}
