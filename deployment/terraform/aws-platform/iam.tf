data "aws_caller_identity" "current" {}

locals {
  common_tags = {
    Project     = "DevOpsHub"
    ManagedBy   = "Terraform"
    Environment = "platform-host"
  }
  account_id         = data.aws_caller_identity.current.account_id
  ecr_repository     = "${var.name_prefix}/platform"
  ecr_repository_arn = "arn:aws:ecr:${var.aws_region}:${local.account_id}:repository/${local.ecr_repository}"
  backup_bucket_name = "${var.name_prefix}-${local.account_id}-${var.aws_region}-backup"
  ec2_instance_arn   = "arn:aws:ec2:${var.aws_region}:${local.account_id}:instance/${aws_instance.platform.id}"
  oidc_subject_main  = "repo:${var.github_repository}:ref:refs/heads/main"
  oidc_subject_prod  = "repo:${var.github_repository}:environment:production"
}

resource "aws_iam_role" "host" {
  name = "${var.name_prefix}-host"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ec2.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
  tags = local.common_tags
}

resource "aws_iam_role_policy_attachment" "ssm_host" {
  role       = aws_iam_role.host.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_role_policy" "ecr_pull" {
  name = "ecr-pull-platform-images"
  role = aws_iam_role.host.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["ecr:GetAuthorizationToken"]
        Resource = "*"
      },
      {
        Effect = "Allow"
        Action = [
          "ecr:BatchCheckLayerAvailability",
          "ecr:BatchGetImage",
          "ecr:GetDownloadUrlForLayer"
        ]
        Resource = local.ecr_repository_arn
      }
    ]
  })
}

resource "aws_iam_role_policy" "backup_upload" {
  name = "write-encrypted-control-plane-backups"
  role = aws_iam_role.host.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["s3:PutObject", "s3:AbortMultipartUpload"]
      Resource = "${aws_s3_bucket.platform_backups.arn}/control-plane/*"
    }]
  })
}

resource "aws_iam_role_policy" "customer_role_assumption" {
  count = length(var.customer_aws_role_arns) == 0 ? 0 : 1

  name = "assume-explicit-customer-roles"
  role = aws_iam_role.host.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["sts:AssumeRole"]
      Resource = sort(tolist(var.customer_aws_role_arns))
    }]
  })
}

resource "aws_iam_role_policy" "host_monitoring" {
  name = "publish-platform-host-monitoring"
  role = aws_iam_role.host.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["ssm:GetParameter"]
        Resource = aws_ssm_parameter.host_monitoring.arn
      },
      {
        Effect = "Allow"
        Action = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = [
          "${aws_cloudwatch_log_group.host.arn}:*",
          "${aws_cloudwatch_log_group.postgresql.arn}:*",
          "${aws_cloudwatch_log_group.postgresql_upgrade.arn}:*",
          "${aws_cloudwatch_log_group.redis_slow_log.arn}:*"
        ]
      },
      {
        Effect   = "Allow"
        Action   = ["cloudwatch:PutMetricData"]
        Resource = "*"
        Condition = {
          StringEquals = { "cloudwatch:namespace" = "Ownlayer/Host" }
        }
      }
    ]
  })
}

resource "aws_iam_instance_profile" "host" {
  name = "${var.name_prefix}-host"
  role = aws_iam_role.host.name
}

resource "aws_iam_openid_connect_provider" "github" {
  url             = "https://token.actions.githubusercontent.com"
  client_id_list  = ["sts.amazonaws.com"]
  thumbprint_list = [var.github_oidc_thumbprint]
  tags            = local.common_tags
}

resource "aws_iam_role" "github_image_publisher" {
  name = "${var.name_prefix}-github-publish"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Federated = aws_iam_openid_connect_provider.github.arn }
      Action    = "sts:AssumeRoleWithWebIdentity"
      Condition = {
        StringEquals = {
          "token.actions.githubusercontent.com:aud" = "sts.amazonaws.com"
          "token.actions.githubusercontent.com:sub" = local.oidc_subject_main
        }
      }
    }]
  })
  tags = local.common_tags
}

resource "aws_iam_role_policy" "github_publish" {
  name = "publish-platform-images"
  role = aws_iam_role.github_image_publisher.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["ecr:GetAuthorizationToken"]
        Resource = "*"
      },
      {
        Effect = "Allow"
        Action = [
          "ecr:BatchGetImage",
          "ecr:BatchCheckLayerAvailability",
          "ecr:CompleteLayerUpload",
          "ecr:DescribeImages",
          "ecr:GetDownloadUrlForLayer",
          "ecr:InitiateLayerUpload",
          "ecr:PutImage",
          "ecr:UploadLayerPart"
        ]
        Resource = local.ecr_repository_arn
      }
    ]
  })
}

resource "aws_iam_role" "github_deployer" {
  name = "${var.name_prefix}-github-deploy"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Federated = aws_iam_openid_connect_provider.github.arn }
      Action    = "sts:AssumeRoleWithWebIdentity"
      Condition = {
        StringEquals = {
          "token.actions.githubusercontent.com:aud" = "sts.amazonaws.com"
          "token.actions.githubusercontent.com:sub" = local.oidc_subject_prod
        }
      }
    }]
  })
  tags = local.common_tags
}

resource "aws_iam_role_policy" "github_deploy" {
  name = "deploy-platform-through-ssm"
  role = aws_iam_role.github_deployer.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = ["ssm:SendCommand"]
        Resource = [
          "arn:aws:ssm:${var.aws_region}::document/AWS-RunShellScript",
          local.ec2_instance_arn
        ]
      },
      {
        Effect   = "Allow"
        Action   = ["ssm:GetCommandInvocation"]
        Resource = "*"
      }
    ]
  })
}
