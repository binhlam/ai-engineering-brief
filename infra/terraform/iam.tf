# ---------------------------------------------------------------------------------------------
# Roles of the task. Execution role = what ECS needs to start the container (pull, logs,
# secrets). Task role = what the application itself may call (S3 runs bucket, SES send).
# ---------------------------------------------------------------------------------------------
data "aws_iam_policy_document" "ecs_tasks_assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }

    condition {
      test     = "ArnLike"
      variable = "aws:SourceArn"
      values   = ["arn:${local.partition}:ecs:${var.aws_region}:${local.account_id}:*"]
    }
  }
}

# --- execution role ---------------------------------------------------------------------------
resource "aws_iam_role" "execution" {
  name               = "${local.name}-task-execution"
  description        = "ai-brief: ECS agent pulls the image, writes logs and reads the SSM secrets"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
}

data "aws_iam_policy_document" "execution" {
  statement {
    sid = "EcrLogin"
    # ecr:GetAuthorizationToken does not support resource-level permissions.
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }

  statement {
    sid = "EcrPull"
    actions = [
      "ecr:BatchCheckLayerAvailability",
      "ecr:BatchGetImage",
      "ecr:GetDownloadUrlForLayer",
    ]
    resources = [aws_ecr_repository.brief.arn]
  }

  statement {
    sid       = "WriteLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.brief.arn}:*"]
  }

  statement {
    sid       = "ReadSecrets"
    actions   = ["ssm:GetParameters"]
    resources = [for p in aws_ssm_parameter.secret : p.arn]
  }

  statement {
    sid     = "DecryptWithAwsManagedSsmKey"
    actions = ["kms:Decrypt"]
    # The key id of alias/aws/ssm is not known before the first SecureString exists, so the
    # statement is narrowed by alias and by calling service instead of by key ARN.
    resources = ["arn:${local.partition}:kms:${var.aws_region}:${local.account_id}:key/*"]

    condition {
      test     = "ForAnyValue:StringEquals"
      variable = "kms:ResourceAliases"
      values   = ["alias/aws/ssm"]
    }

    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["ssm.${var.aws_region}.amazonaws.com"]
    }
  }
}

resource "aws_iam_role_policy" "execution" {
  name   = "${local.name}-task-execution"
  role   = aws_iam_role.execution.id
  policy = data.aws_iam_policy_document.execution.json
}

# --- task role --------------------------------------------------------------------------------
resource "aws_iam_role" "task" {
  name               = "${local.name}-task"
  description        = "ai-brief: the application reads/writes its runs bucket and sends mail through SES"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
}

data "aws_iam_policy_document" "task" {
  statement {
    sid       = "ListRunsBucket"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.runs.arn]
  }

  statement {
    sid       = "ReadWriteRunObjects"
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = ["${aws_s3_bucket.runs.arn}/*"]
  }

  statement {
    sid     = "SendMailFromOneAddress"
    actions = ["ses:SendEmail", "ses:SendRawEmail"]
    # The sending identity, plus the verified recipient identity while in the sandbox (SES
    # authorizes a send against every identity involved that belongs to this account).
    resources = concat(
      [aws_sesv2_email_identity.domain.arn],
      aws_sesv2_email_identity.sandbox_recipient[*].arn,
    )

    condition {
      test     = "StringEquals"
      variable = "ses:FromAddress"
      values   = [var.mail_from]
    }
  }
}

resource "aws_iam_role_policy" "task" {
  name   = "${local.name}-task"
  role   = aws_iam_role.task.id
  policy = data.aws_iam_policy_document.task.json
}
