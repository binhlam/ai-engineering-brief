resource "aws_ecs_cluster" "brief" {
  name = local.name

  setting {
    name  = "containerInsights"
    value = "disabled" # one short task a day; not worth the metric cost
  }
}

resource "aws_ecs_cluster_capacity_providers" "brief" {
  cluster_name       = aws_ecs_cluster.brief.name
  capacity_providers = ["FARGATE"]
}

locals {
  container_name = "brief"

  container = merge(
    {
      name      = local.container_name
      image     = "${aws_ecr_repository.brief.repository_url}:${var.image_tag}"
      essential = true
      command   = ["run", "--llm", "api", "--mail", "ses"]

      # Seconds between SIGTERM and SIGKILL when the task is stopped (Fargate maximum: 120).
      # This is NOT a run-time limit: ECS has no maximum task duration. The hard limit of a
      # run is enforced by the application / entrypoint (var.task_hard_timeout_seconds).
      stopTimeout = 120

      # The image runs as the non-root user `brief`; only /tmp is used for writing.
      environment = [
        { name = "AWS_DEFAULT_REGION", value = var.aws_region },
        { name = "AWS_REGION", value = var.aws_region },
        { name = "BRIEF_HOME", value = "/tmp/runs" },
        { name = "BRIEF_MAIL_FROM", value = var.mail_from },
        { name = "BRIEF_S3_BUCKET", value = aws_s3_bucket.runs.bucket },
        { name = "BRIEF_SLACK_CHANNEL", value = var.slack_channel },
        { name = "BRIEF_SUBJECT_PREFIX", value = var.subject_prefix },
      ]

      secrets = [
        for name in sort(tolist(local.ssm_secret_names)) :
        { name = name, valueFrom = aws_ssm_parameter.secret[name].arn }
      ]

      logConfiguration = {
        logDriver = "awslogs"
        options = {
          "awslogs-group"         = aws_cloudwatch_log_group.brief.name
          "awslogs-region"        = var.aws_region
          "awslogs-stream-prefix" = local.container_name
        }
      }

      # Listed explicitly (empty) so the registered definition equals this one and
      # Terraform does not plan a replacement on every run.
      cpu            = 0
      portMappings   = []
      mountPoints    = []
      volumesFrom    = []
      systemControls = []
    },
    var.task_hard_timeout_seconds == null ? {} : {
      # GNU timeout from the base image: SIGTERM after n seconds, SIGKILL 30 s later, exit 124.
      entryPoint = ["timeout", "-k", "30", tostring(var.task_hard_timeout_seconds), "brief"]
    },
  )
}

resource "aws_ecs_task_definition" "brief" {
  family                   = local.name
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.task_cpu
  memory                   = var.task_memory
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.task.arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "ARM64"
  }

  container_definitions = jsonencode([local.container])
}
